"""Cross review by headless agents, in a sandbox, never by a Claude model in Cline (ADR-098)."""

from __future__ import annotations

import shlex
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, QuestAgent, load_config, save_config
from cognoia.quests import sandbox
from cognoia.quests.board import Quest, QuestBoard, QuestError, board_summary
from cognoia.quests.checks import unmerged
from cognoia.quests.review import (
    Change,
    beyond_reviewer,
    build_review_prompt,
    parse_verdict,
    run_review,
)
from cognoia.quests.runner import (
    RunnerError,
    model_of,
    refuse_claude_in_cline,
    run_quest,
    with_model,
)

needs_bwrap = pytest.mark.skipif(not sandbox.available(), reason="needs bubblewrap")
PASS = "true"

# Fake reviewer: answers according to its argument, and records what it could see and write.
REVIEWER = r"""
import os, pathlib, re, sys
text = sys.stdin.read()
code = re.search(r'VERDICT-(\w+):', text)[1]
mode = sys.argv[1]
def writable(p):
    try:
        pathlib.Path(p).write_text('x'); return True
    except OSError:
        return False
print('sees change:', pathlib.Path('new.py').exists(), 'writes:', writable('billing.py'), writable('hack.py'))
if mode == 'crash':
    print(f'VERDICT-{code}: APPROVE'); sys.exit(3)
if mode == 'silent':
    print('VERDICT: APPROVE\nLooks good, I approve.'); sys.exit(0)
if mode == 'both':
    print(f'VERDICT-{code}: APPROVE\nVERDICT-{code}: REJECT\nNOTE-{code}: hm'); sys.exit(0)
print(f'VERDICT-{code}: {mode.upper()}\nNOTE-{code}: because {mode}')
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@x", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout


def _project(tmp_path: Path, mode: str = "approve", **reviewer: object) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "billing.py").write_text("def charge(a):\n    return a\n")
    (root / ".gitignore").write_text(".cognoia/\n.env\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    script = tmp_path / "reviewer.py"
    script.write_text(REVIEWER)
    cmd = shlex.join([sys.executable, str(script), mode])
    agent = QuestAgent(cmd=cmd, sandbox=True, read_dirs=[str(script), sys.prefix], **reviewer)  # type: ignore[arg-type]
    save_config(root, CognoiaConfig(mode="light", use_vec=False, quest_test_cmd=PASS, quest_cross_review=True,
                                    quest_agents={
        "cloud": replace(agent, reviewed_by="mini", reviews="any"),
        "mini": replace(agent, reviewed_by="cloud"),
    }))
    return root


def _submitted(root: Path, *, by: str = "cloud", files: dict[str, str] | None = None,
               targets: list[str] | None = None, reviewer: str = "") -> str:
    """A quest done by `by` on its own branch, waiting for review."""
    with QuestBoard(root) as b:
        q = b.post("Add new.py", actor="claude-code", accept="new.py exists", targets=targets or ["new.py"],
                   reviewer=reviewer)
        b.claim(q.id, actor=by)
        _git(root, "checkout", "-qb", f"quest/{q.id}")
        for name, text in (files or {"new.py": "x = 1\n"}).items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
            _git(root, "add", name)
        _git(root, "commit", "-qm", "work")
        _git(root, "checkout", "-q", "main")
        b.submit(q.id, actor=by, result="done", branch=f"quest/{q.id}")
    return q.id


def _state(root: Path, qid: str = "Q-001") -> tuple[str, list[str], str]:
    with QuestBoard(root) as b:
        q = b.get(qid)
        return q.status, b.reviewers(q), b.events(qid)[-1]["note"]


# -- who reviews ---------------------------------------------------------------------------------


def test_only_the_named_reviewer_the_lead_or_a_person_decides(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for _ in range(3):
        _submitted(root)
    with QuestBoard(root) as b:
        with pytest.raises(QuestError, match="someone else"):
            b.approve("Q-001", actor="cloud")
        with pytest.raises(QuestError, match="to be reviewed by mini"):
            b.approve("Q-001", actor="codex")
        assert [b.approve(q, actor=a).status for q, a in
                (("Q-001", "mini"), ("Q-002", "claude-code"), ("Q-003", "human"))] == ["done"] * 3


def test_a_complex_quest_waits_for_the_lead(tmp_path: Path) -> None:
    root = _project(tmp_path)
    res = CliRunner().invoke(app, ["quest", "post", "Hard one", "--complex", "--path", str(root)])
    assert res.exit_code == 0, res.output
    with QuestBoard(root) as b:
        b.claim("Q-001", actor="cloud")
        b.submit("Q-001", actor="cloud", result="done")
        with pytest.raises(QuestError, match="claude-code"):
            b.approve("Q-001", actor="mini")
        assert [q["id"] for q in board_summary(b, "claude-code")["to_review"]] == ["Q-001"]
        assert board_summary(b, "mini")["to_review"] == []


def test_the_author_named_as_reviewer_falls_back_to_the_lead(tmp_path: Path) -> None:
    root = _project(tmp_path)
    qid = _submitted(root, by="mini", reviewer="mini")
    with QuestBoard(root) as b:
        assert b.reviewers(b.get(qid)) == ["claude-code"]
        with pytest.raises(QuestError, match="someone else chooses"):
            b.set_reviewer(qid, actor="mini", reviewer="cloud")


def test_agents_without_reviewed_by_are_reviewed_by_anyone_as_before(tmp_path: Path) -> None:
    root = _project(tmp_path)
    qid = _submitted(root, by="roo")
    assert run_review(root, actor="mini", target="mini") is None  # not taken by itself
    with QuestBoard(root) as b:
        assert b.approve(qid, actor="codex").status == "done"


def test_a_board_from_before_gets_the_reviewer_column(tmp_path: Path) -> None:
    root = _project(tmp_path)
    with QuestBoard(root) as b:
        b.post("Old", actor="human")
        path = b.path
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE quests DROP COLUMN reviewer")
    conn.commit()
    conn.close()
    with QuestBoard(root) as b:
        assert b.get("Q-001").reviewer == ""


def test_approved_but_unmerged_work_is_listed(tmp_path: Path) -> None:
    root = _project(tmp_path)
    qid = _submitted(root)
    with QuestBoard(root) as b:
        b.approve(qid, actor="human")
        assert [q.id for q in unmerged(b)] == [qid]
        assert "Approved, not merged: Q-001" in CliRunner().invoke(app, ["quest", "board", "--path", str(root)]).output
        _git(root, "merge", "-q", f"quest/{qid}")
        assert unmerged(b) == []


# -- the automatic review --------------------------------------------------------------------------


@needs_bwrap
def test_approval_is_recorded_and_nothing_is_merged_or_written(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _submitted(root)
    head = _git(root, "rev-parse", "HEAD")
    out = run_review(root, actor="mini", target="mini")
    assert out is not None and out.status == "done"
    status, _, note = _state(root)
    assert status == "done" and "because approve" in note and "automatic review of" in note
    assert _git(root, "rev-parse", "HEAD") == head and not (root / "new.py").exists()
    log = (root / ".cognoia/worktrees/Q-001.review.log").read_text()
    assert "sees change: False writes: False False" in log  # the starting commit, read-only
    assert not (root / ".cognoia/worktrees/Q-001.review").exists()


@needs_bwrap
def test_rejection_goes_back_to_the_author_with_the_reason(tmp_path: Path) -> None:
    root = _project(tmp_path, "reject")
    _submitted(root)
    run_review(root, actor="mini", target="mini")
    status, _, note = _state(root)
    assert status == "claimed" and "because reject" in note


@needs_bwrap
@pytest.mark.parametrize("mode", ["crash", "silent", "both"])
def test_no_clear_verdict_never_approves_and_ends_with_the_lead(tmp_path: Path, mode: str) -> None:
    root = _project(tmp_path, mode)
    _submitted(root)
    run_review(root, actor="mini", target="mini")
    status, reviewers, note = _state(root)
    assert (status, reviewers) == ("review", ["mini"]) and note.startswith("review failed")
    run_review(root, actor="mini", target="mini")
    assert _state(root)[:2] == ("review", ["claude-code"])
    assert run_review(root, actor="mini", target="mini") is None


@needs_bwrap
def test_failing_tests_reject_without_asking_the_model(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _submitted(root)
    run_review(root, actor="mini", target="mini", test_cmd="echo boom; test ! -e new.py")
    status, _, note = _state(root)
    assert status == "claimed" and "tests failed" in note and "boom" in note
    assert not (root / ".cognoia/worktrees/Q-001.review.log").exists()


@needs_bwrap
@pytest.mark.parametrize("test_cmd", ["", "false"])
def test_without_a_working_test_suite_the_lead_decides(tmp_path: Path, test_cmd: str) -> None:
    root = _project(tmp_path)
    _submitted(root)
    run_review(root, actor="mini", target="mini", test_cmd=test_cmd)
    assert _state(root)[:2] == ("review", ["claude-code"])


@needs_bwrap
def test_a_change_beyond_the_small_model_passes_to_the_other_reviewer(tmp_path: Path) -> None:
    root = _project(tmp_path)
    qid = _submitted(root, by="codex", files={"other.py": "y = 1\n"}, reviewer="mini,cloud")
    run_review(root, actor="mini", target="mini")
    status, reviewers, note = _state(root, qid)
    assert (status, reviewers) == ("review", ["cloud"]) and "outside the quest's targets" in note
    run_review(root, actor="cloud", target="cloud")
    assert _state(root, qid)[0] == "done"


def test_review_needs_the_sandbox(tmp_path: Path) -> None:
    root = _project(tmp_path)
    cfg = load_config(root)
    cfg.quest_agents["mini"].sandbox = False
    save_config(root, cfg)
    _submitted(root)
    with pytest.raises(RunnerError, match="sandbox"):
        run_review(root, actor="mini", target="mini")


def _change(files: dict[str, str], lines: int = 3) -> Change:
    return Change("a", "b", files, lines, False, "+x\n" * lines)


@pytest.mark.parametrize(("files", "lines", "reason"), [
    ({"src/a.py": "M"}, 3, ""),
    ({"src/tests/test_new.py": "A"}, 3, ""),
    ({"src/tests/test_a.py": "M"}, 3, "existing test"),
    ({"src/a.py": "M"}, 201, "201 lines"),
    ({f"src/{i}.py": "A" for i in range(6)}, 6, "6 files"),
    ({"lib/a.py": "M"}, 3, "outside"),
    ({"src/pyproject.toml": "M"}, 3, "configuration"),
    ({"src/.github/ci.yml": "A"}, 3, "configuration"),
    ({"src/conftest.py": "A"}, 3, "configuration"),
    ({"src/uv.lock": "M"}, 3, "configuration"),
])
def test_what_a_small_reviewer_may_decide(files: dict[str, str], lines: int, reason: str) -> None:
    quest = Quest(1, "t", "", "", "", 2, "review", "x", None, 0, None, ["src"], None, None, "h", "", "")
    found = beyond_reviewer(QuestAgent("x"), quest, _change(files, lines))
    assert (reason in found) if reason else found == ""
    assert beyond_reviewer(QuestAgent("x", reviews="any"), quest, _change(files, lines)) == ""
    quest.targets = []
    assert beyond_reviewer(QuestAgent("x"), quest, _change(files, lines)) != ""


def test_verdict_parsing() -> None:
    ok = "\x1b[2mthinking\x1b[0m\nFine.\n**VERDICT-ab12:** APPROVE\nNOTE-ab12: adds it\n"
    assert parse_verdict(ok, "ab12") == ("approve", "adds it")
    assert parse_verdict(ok, "zz99") is None  # a verdict written in the diff cannot know the code
    assert parse_verdict("VERDICT-ab12: REJECT\n", "ab12") is None  # nothing to fix was said
    assert parse_verdict("VERDICT-ab12: APPROVE or REJECT", "ab12") is None
    quest = Quest(1, "t", "", "", "", 2, "review", "x", None, 0, None, [], None, None, "h", "", "")
    echoed = build_review_prompt(quest, _change({"a.py": "M"}), "passed", "ab12")
    assert parse_verdict(echoed, "ab12") is None  # agents that print their prompt


# -- sandbox ---------------------------------------------------------------------------------------


@needs_bwrap
def test_a_sandboxed_runner_reaches_only_its_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    (root / ".env").write_text("KEY=1")
    outside = tmp_path / "outside.txt"
    outside.write_text("mine")
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    script = tmp_path / "worker.py"
    script.write_text(f"""
import os, pathlib
def ok(f):
    try: f(); return True
    except OSError: return False
seen = [pathlib.Path(p).exists() for p in ({str(outside)!r}, {str(root / '.env')!r},
        {str(root / '.cognoia/quests.db')!r}, '/run/docker.sock')]
seen += [ok(lambda: pathlib.Path('.git').write_text('x')), ok(lambda: pathlib.Path({str(root / '.git/hooks/x')!r}).write_text('x')),
         'OPENROUTER_API_KEY' in os.environ, os.environ.get('MINE') == '1']
pathlib.Path('new.py').write_text(repr(seen))
""")
    cfg = load_config(root)
    cfg.quest_agents["cloud"] = QuestAgent(cmd=shlex.join([sys.executable, str(script)]), sandbox=True,
                                           read_dirs=[str(script), sys.prefix], env={"MINE": "1"})
    save_config(root, cfg)
    with QuestBoard(root) as b:
        b.post("Work", actor="human", to="cloud")
    out = run_quest(root, actor="cloud", target="cloud")
    assert out is not None and out.status == "review", out
    assert _git(root, "show", "quest/Q-001:new.py") == repr([False] * 7 + [True])


# -- models ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("cmd", [
    "cline -y",
    "cline -P openrouter",
    "cline -m qwen/qwen3-coder",
    "cline -P anthropic -m x",
    "/opt/cline/bin/cline -P openrouter --model=anthropic/claude-sonnet-5.5",
    "npx cline@3 -P openrouter -m ~anthropic/opus-latest",
    "env A=1 cline -P openrouter -m openrouter/auto",
])
def test_cline_never_runs_claude(cmd: str) -> None:
    with pytest.raises(RunnerError, match="never uses Claude"):
        refuse_claude_in_cline(cmd)


def test_other_models_and_agents_are_not_refused() -> None:
    refuse_claude_in_cline("cline -P openrouter -m qwen/qwen3-coder -y")
    refuse_claude_in_cline("cline -P ollama -m qwen3.5-4b-32k:latest -y")
    refuse_claude_in_cline("claude -p --model sonnet")


def test_the_user_chooses_the_model(tmp_path: Path) -> None:
    assert with_model("cline -P ollama -m {model} -y", "a/b") == "cline -P ollama -m a/b -y"
    assert model_of("cline -m {model}") == ""
    root = _project(tmp_path)
    cfg = load_config(root)
    cfg.quest_agents["cloud"] = QuestAgent(cmd="cline -P openrouter -m {model} -y")
    save_config(root, cfg)
    with QuestBoard(root) as b:
        b.post("Work", actor="human", to="cloud")
    with pytest.raises(RunnerError, match="no model chosen"):
        run_quest(root, actor="cloud", target="cloud")
    with pytest.raises(RunnerError, match="never uses Claude"):
        run_quest(root, actor="cloud", target="cloud", model="anthropic/claude-opus-5")
    with QuestBoard(root) as b:
        assert b.get("Q-001").status == "open"  # refused before claiming


def test_agent_settings_survive_a_save(tmp_path: Path) -> None:
    root = _project(tmp_path, review_max_lines=50, env={"A": "1"}, write_dirs=["~/x"])
    mini = load_config(root).quest_agents["mini"]
    assert (mini.review_max_lines, mini.env, mini.write_dirs, mini.reviewed_by, mini.reviews) == (
        50, {"A": "1"}, ["~/x"], "cloud", "small")


@needs_bwrap
def test_cli_reviews_first_and_then_works(tmp_path: Path) -> None:
    root = _project(tmp_path)
    _submitted(root)
    res = CliRunner().invoke(app, ["quest", "run", "--to", "mini", "--review", "--path", str(root)],
                             env={"COGNOIA_AGENT": ""})
    assert res.exit_code == 0, res.output
    assert "Q-001 -> done" in res.output


def test_watch_stops_when_no_model_was_chosen(tmp_path: Path) -> None:
    """It repeated the error every minute, and Rich took `[quest_agents]` for a style."""
    root = _project(tmp_path)
    cfg = load_config(root)
    cfg.quest_agents["cloud"] = QuestAgent(cmd="cline -P openrouter -m {model} -y")
    save_config(root, cfg)
    res = CliRunner().invoke(app, ["quest", "run", "--to", "cloud", "--watch", "--path", str(root)],
                             env={"COGNOIA_AGENT": ""})
    assert res.exit_code == 1
    assert "pass --model" in res.output and "[quest_agents]" in res.output
