"""Hand-in checks and the per-agent scoreboard (ADR-088)."""

from __future__ import annotations

import statistics
import subprocess
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.quests.board import QuestBoard, QuestError, quest_action
from cognoia.quests.checks import CHECK_TAG, agent_stats, cancelled_count, checked_submit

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
        rel = b.post("Released", actor="claude-code", to="codex")
        b.claim(rel.id, actor="codex")
        b.release(rel.id, actor="codex", note="no time for it")
        b.claim(rel.id, actor="codex")
        b.submit(rel.id, actor="codex", result="done")
        b.approve(rel.id, actor="claude-code")
        doomed = b.post("Doomed", actor="claude-code")
        b.cancel(doomed.id, actor="claude-code", note="dropped")
        rows = {s.agent: s for s in agent_stats(b)}
        assert cancelled_count(b) == 1
    assert (rows["codex"].done, rows["codex"].first_try, rows["codex"].rejects) == (2, 0, 1)
    assert (rows["ms-deepseek"].done, rows["ms-deepseek"].first_try) == (1, 1)
    assert rows["ms-deepseek"].median_minutes == pytest.approx(statistics.median(rows["ms-deepseek"].durations))

    res = runner.invoke(app, ["quest", "stats", "--path", str(root)])
    assert res.exit_code == 0 and "ms-deepseek" in res.output and "1/1" in res.output
    assert "median min" in res.output and "cancelled: 1" in res.output
