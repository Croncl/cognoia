"""Checks on a quest hand-in, and how each agent has done on the board (ADR-088).

A chat agent says what it did in its own words, and on 2026-12-21 that was not enough: Codex
submitted Q-007 with branch "master" and then with a quest branch without a single commit,
both times saying the docstrings were in. `checked_submit` asks git instead, before the quest
goes to review: the branch must exist, must not be the main branch, and must hold commits of
its own. Files changed outside the quest's targets, and dependency cycles or layer violations
that the branch brings in (ADR-092), do not stop the hand-in, but the reviewer reads about them
in the result.

`agent_stats` is the scoreboard used to decide who gets the next quest: how many each agent
finished, how many on the first try, how often it was sent back and how long it typically takes.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from statistics import median

from cognoia.ast_engine.detect import classify_file
from cognoia.config import main_worktree_root
from cognoia.fault import log_error
from cognoia.quests.board import Quest, QuestBoard, QuestError

CHECK_TAG = "[submit check]"
# Events that take a quest off the straight path from claim to approval.
SETBACKS = frozenset({"reject", "reject+block", "block", "release", "fallback"})


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def unmerged(board: QuestBoard) -> list[Quest]:
    """Approved quests whose branch is not in the main checkout yet: approving never merges, and
    a new quest starts from the main checkout without that work (ADR-098)."""
    done = [q for q in board.list(("done",)) if q.branch]
    if not done:
        return []
    main = main_worktree_root(board.repo_root) or board.repo_root
    out = _git(main, "for-each-ref", "--no-merged=HEAD", "--format=%(refname:short)", "refs/heads").stdout
    names = set(out.splitlines())
    return [q for q in done if q.branch in names]


def uncommitted_warning(repo_root: Path) -> str:
    """What the main checkout has not committed: a quest starts from HEAD, so its runner does
    not see it (ADR-099). '' when there is nothing, or no git."""
    main = main_worktree_root(repo_root) or repo_root
    proc = _git(main, "status", "--porcelain", "-z", "--no-renames", "--", ".", ":(exclude).cognoia")
    files = [row[3:] for row in proc.stdout.split("\0") if row] if proc.returncode == 0 else []
    if not files:
        return ""
    some = ", ".join(files[:3]) + (", ..." if len(files) > 3 else "")
    return f"{len(files)} uncommitted change(s) ({some}): the runner starts from HEAD and will not see them"


def _target_paths(targets: list[str]) -> list[str]:
    """Files or folders a quest is about: graph node ids (`path::Symbol`) count as their file."""
    return [t.split("::", 1)[0].rstrip("/") for t in targets if t.strip()]


def _uncommitted_worktree(main: Path, branch: str) -> Path | None:
    """The worktree that has `branch` checked out, when it holds uncommitted changes."""
    listing = _git(main, "worktree", "list", "--porcelain").stdout
    path: Path | None = None
    for line in listing.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line == f"branch refs/heads/{branch}" and path is not None:
            return path if _git(path, "status", "--porcelain").stdout.strip() else None
    return None


# README.md, README.en.md, README.zh-CN.md: one document, several languages.
_TRANSLATION = re.compile(r"^(.+?)(\.[a-z]{2}(-[A-Z]{2})?)?\.md$")


def _translation_warnings(main: Path, branch: str, changed: set[str]) -> list[str]:
    """Translations of a changed document that the branch left alone: tests do not catch it."""
    if not any(f.endswith(".md") for f in changed):
        return []
    groups: dict[tuple[str, str], list[str]] = {}
    for f in _git(main, "ls-tree", "-r", "-z", "--name-only", branch).stdout.split("\0")[:-1]:
        folder, _, name = f.rpartition("/")
        if match := _TRANSLATION.match(name):
            groups.setdefault((folder, match[1]), []).append(f)
    warnings = []
    for files in groups.values():
        done = [f for f in files if f in changed]
        left = [f for f in files if f not in changed]
        if done and left:
            warnings.append(f"{', '.join(done)} changed but not its translations: {', '.join(left)}")
    return warnings


def submission_problems(repo_root: Path, quest: Quest, branch: str | None) -> tuple[list[str], list[str]]:
    """(errors, warnings) for handing `quest` in on `branch`. Errors stop the submit.

    Outside a git repository nothing is checked: the board also serves quests without code."""
    main = main_worktree_root(repo_root) or repo_root
    if _git(main, "rev-parse", "--git-dir").returncode != 0:
        return [], []
    if not branch:
        warn = ["no branch given: the reviewer has to find the work alone"] if quest.targets else []
        return [], warn
    base = _git(main, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch in {base, "HEAD"}:
        error = (f"branch {branch!r} is the main checkout's branch, not the quest's: commit the work on "
                 f"its own branch (git worktree add .cognoia/worktrees/{quest.id} -b quest/{quest.id}) "
                 f"and submit that one")
        return [error], []
    if _git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode != 0:
        return [f"branch {branch!r} does not exist in this repository"], []
    ahead = _git(main, "rev-list", "--count", f"{base}..{branch}").stdout.strip()
    if ahead == "0":
        dirty = _uncommitted_worktree(main, branch)
        hint = f"; {dirty} has uncommitted changes: commit them" if dirty else ""
        return [f"branch {branch!r} has no commits beyond {base}: nothing to review{hint}"], []
    warnings: list[str] = []
    changed = _git(main, "diff", "--name-only", "-z", f"{base}...{branch}").stdout.split("\0")[:-1]
    targets = _target_paths(quest.targets)
    if targets:
        outside = [f for f in changed if not any(f == t or f.startswith(t + "/") for t in targets)]
        if outside:
            warnings.append(f"changes outside the quest's targets ({', '.join(targets)}): {', '.join(outside)}")
    warnings += _translation_warnings(main, branch, set(changed))
    return [], warnings + _architecture_warnings(main, base, branch, set(changed))


def _architecture_warnings(main: Path, base: str, branch: str, changed: set[str]) -> list[str]:
    """New cycles and layer violations of the branch, against the commit it started from."""
    if not (main / ".cognoia" / "structure.db").exists() or not any(
        (kind := classify_file(f)) and kind[0] == "code" for f in changed
    ):
        return []
    from cognoia.ast_engine.regressions import check_refs

    start = _git(main, "merge-base", base, branch).stdout.strip()
    try:
        return [str(f) for f in check_refs(main, start, branch, changed) or []]
    except Exception as exc:  # noqa: BLE001 - a failed check must not block the hand-in
        log_error(main, "quest architecture check", exc)
        return []


def checked_submit(board: QuestBoard, qid: str, *, actor: str, result: str,
                   branch: str | None) -> tuple[Quest, list[str]]:
    """`board.submit` after `submission_problems`: raises QuestError on an error; warnings are
    returned and appended to the result, so the reviewer sees them too."""
    quest = board.get(qid)
    errors, warnings = submission_problems(board.repo_root, quest, branch)
    if errors:
        raise QuestError("; ".join(errors))
    if warnings and result.strip():
        result = result.rstrip() + "\n" + "\n".join(f"{CHECK_TAG} {w}" for w in warnings)
    return board.submit(qid, actor=actor, result=result, branch=branch), warnings


@dataclass
class AgentStats:
    """One agent's record on the board."""

    agent: str
    done: int = 0
    first_try: int = 0       # done with no rejection, block or release
    rejects: int = 0         # times a reviewer sent its work back
    blocked: int = 0         # quests it holds that are blocked now
    in_progress: int = 0     # claimed or in review now
    minutes: list[float] = field(default_factory=list)  # claim -> last submit, per finished quest

    @property
    def median_minutes(self) -> float | None:
        """Median minutes from claim to the hand-in that was approved."""
        return median(self.minutes) if self.minutes else None


def _ts(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def agent_stats(board: QuestBoard) -> list[AgentStats]:
    """Per holder, from the quests and their events: most finished first."""
    stats: dict[str, AgentStats] = {}
    for q in board.list(None):
        if not q.holder:
            continue
        s = stats.setdefault(q.holder, AgentStats(q.holder))
        events = board.events(q.id)
        s.rejects += sum(1 for e in events if e["event"] == "reject")
        if q.status == "done":
            s.done += 1
            s.first_try += not any(e["event"] in SETBACKS for e in events)
            claims = [_ts(e["at"]) for e in events if e["event"] == "claim" and e["actor"] == q.holder]
            submits = [_ts(e["at"]) for e in events if e["event"] == "submit"]
            if claims and submits and claims[0] and submits[-1]:
                s.minutes.append((submits[-1] - claims[0]).total_seconds() / 60)
        elif q.status == "blocked":
            s.blocked += 1
        elif q.status in ("claimed", "review"):
            s.in_progress += 1
    return sorted(stats.values(), key=lambda s: (-s.done, -s.first_try, s.agent))
