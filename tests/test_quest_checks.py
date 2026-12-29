"""Hand-in checks and the per-agent scoreboard (ADR-088)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.quests.board import QuestBoard, QuestError, quest_action
from cognoia.quests.checks import CHECK_TAG, agent_stats, checked_submit

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout


def _repo(root: Path) -> Path:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "src").mkdir()
    (root / "src" / "billing.py").write_text("def charge(a):\n    return a\n", encoding="utf-8")
    (root / "README.md").write_text("billing\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    save_config(root, CognoiaConfig(mode="light", use_vec=False))
    return root


def _claimed(board: QuestBoard) -> str:
    q = board.post("Docstring in charge", actor="claude-code", to="codex", targets=["src/billing.py::charge"])
    board.claim(q.id, actor="codex")
    return q.id


def _worktree(root: Path, qid: str) -> Path:
    wt = root / ".cognoia" / "worktrees" / qid
    _git(root, "worktree", "add", "-q", str(wt), "-b", f"quest/{qid}")
    return wt


def test_the_main_branch_or_a_missing_branch_is_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        qid = _claimed(b)
        with pytest.raises(QuestError, match="main checkout's branch"):
            checked_submit(b, qid, actor="codex", result="done", branch="main")
        with pytest.raises(QuestError, match="does not exist"):
            checked_submit(b, qid, actor="codex", result="done", branch="quest/Q-404")
        assert b.get(qid).status == "claimed"


def test_a_branch_without_commits_is_refused_and_points_at_uncommitted_work(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        qid = _claimed(b)
        wt = _worktree(root, qid)
        (wt / "src" / "billing.py").write_text('def charge(a):\n    """Charge."""\n    return a\n', encoding="utf-8")
        with pytest.raises(QuestError, match="no commits beyond main.*uncommitted changes"):
            checked_submit(b, qid, actor="codex", result="docstrings are in", branch=f"quest/{qid}")
        # Through the MCP entry point the refusal is an error answer, and the quest stays claimed.
        answer = quest_action(root, "submit", actor="codex", id=qid, note="done", branch=f"quest/{qid}")
        assert "no commits beyond main" in answer["error"] and b.get(qid).status == "claimed"

        _git(wt, "commit", "-qam", "docstring")
        q, warnings = checked_submit(b, qid, actor="codex", result="docstring added", branch=f"quest/{qid}")
        assert q.status == "review" and warnings == [] and CHECK_TAG not in (q.result or "")


def test_changes_outside_the_targets_are_reported_to_the_reviewer(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        qid = _claimed(b)
        wt = _worktree(root, qid)
        (wt / "src" / "billing.py").write_text('def charge(a):\n    """Charge."""\n    return a\n', encoding="utf-8")
        (wt / "README.md").write_text("billing, rewritten\n", encoding="utf-8")
        _git(wt, "commit", "-qam", "docstring and more")
        answer = quest_action(root, "submit", actor="codex", id=qid, note="done", branch=f"quest/{qid}")
        assert answer["status"] == "review"
        assert answer["warnings"] == ["changes outside the quest's targets (src/billing.py): README.md"]
        assert f"{CHECK_TAG} changes outside" in b.get(qid).result


def test_cli_submit_refuses_and_stats_count_first_tries(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        qid = _claimed(b)
    res = runner.invoke(app, ["quest", "submit", qid, "-r", "done", "--branch", "main",
                              "--as", "codex", "--path", str(root)])
    assert res.exit_code == 1 and "main checkout's branch" in res.output

    with QuestBoard(root) as b:
        wt = _worktree(root, qid)
        (wt / "src" / "billing.py").write_text('def charge(a):\n    """Charge."""\n    return a\n', encoding="utf-8")
        _git(wt, "commit", "-qam", "docstring")
        checked_submit(b, qid, actor="codex", result="first try", branch=f"quest/{qid}")
        b.reject(qid, actor="claude-code", note="say what it returns")
        checked_submit(b, qid, actor="codex", result="second try", branch=f"quest/{qid}")
        b.approve(qid, actor="claude-code")
        other = b.post("Another", actor="claude-code", to="ms-deepseek")
        b.claim(other.id, actor="ms-deepseek")
        b.submit(other.id, actor="ms-deepseek", result="done")
        b.approve(other.id, actor="claude-code")
        rows = {s.agent: s for s in agent_stats(b)}
    assert (rows["codex"].done, rows["codex"].first_try, rows["codex"].rejects) == (1, 0, 1)
    assert (rows["ms-deepseek"].done, rows["ms-deepseek"].first_try) == (1, 1)
    assert rows["ms-deepseek"].median_minutes is not None

    res = runner.invoke(app, ["quest", "stats", "--path", str(root)])
    assert res.exit_code == 0 and "ms-deepseek" in res.output and "0/1" in res.output
    assert "median min" in res.output and "avg min" not in res.output and "cancelled: 0" in res.output


@pytest.mark.parametrize("setback", ["release", "block", "reject+block"])
def test_a_quest_with_a_setback_is_not_a_first_try(tmp_path: Path, setback: str) -> None:
    with QuestBoard(_repo(tmp_path)) as b:
        qid = b.post("Docstring in charge", actor="claude-code").id  # for anyone
        b.claim(qid, actor="codex")
        if setback == "release":
            b.release(qid, actor="codex")
        elif setback == "block":
            b.block(qid, actor="codex", note="waits for a key")
            b.reopen(qid, actor="human")
        else:
            for _ in range(3):
                b.submit(qid, actor="codex", result="done")
                b.reject(qid, actor="claude-code", note="not yet")
            b.reopen(qid, actor="human")
        # Whoever finishes it, the quest did not go through on the first try.
        b.claim(qid, actor="ms-deepseek")
        b.submit(qid, actor="ms-deepseek", result="done")
        b.approve(qid, actor="claude-code")
        rows = {s.agent: s for s in agent_stats(b)}
    assert (rows["ms-deepseek"].done, rows["ms-deepseek"].first_try) == (1, 0)


def test_the_time_is_the_median_so_a_stalled_quest_does_not_drag_it(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        for minutes in (2, 4, 1440):
            qid = _claimed(b)
            b.submit(qid, actor="codex", result="done")
            b.approve(qid, actor="claude-code")
            b.conn.execute("UPDATE quest_events SET at = ? WHERE seq = ? AND event = 'claim'",
                           ("2026-01-01T00:00:00+00:00", int(qid[2:])))
            at = f"2026-01-{1 + minutes // 1440:02d}T00:{minutes % 1440:02d}:00+00:00"
            b.conn.execute("UPDATE quest_events SET at = ? WHERE seq = ? AND event = 'submit'", (at, int(qid[2:])))
        (row,) = agent_stats(b)
    assert row.median_minutes == 4


def test_stats_show_the_cancelled_quests_even_when_none_was_taken(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        q = b.post("Dropped", actor="claude-code")
        b.cancel(q.id, actor="claude-code")
    res = runner.invoke(app, ["quest", "stats", "--path", str(root)])
    assert res.exit_code == 0 and "cancelled: 1" in res.output


def test_a_translation_left_behind_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    for name in ("README.en.md", "README.zh-CN.md", "NOTES.md"):
        (root / name).write_text("billing\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "docs")
    with QuestBoard(root) as b:
        q = b.post("Document", actor="claude-code", to="codex")
        b.claim(q.id, actor="codex")
        wt = _worktree(root, q.id)
        (wt / "README.md").write_text("billing, rounded\n", encoding="utf-8")
        _git(wt, "commit", "-qam", "readme")
        _, warnings = checked_submit(b, q.id, actor="codex", result="done", branch=f"quest/{q.id}")
    assert warnings == ["README.md changed but not its translations: README.en.md, README.zh-CN.md"]
