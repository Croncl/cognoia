"""Questboard (ADR-073): lifecycle, rules shared by every agent, races, MCP tool, CLI."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import threading
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.agents.mcp_server import create_mcp_server
from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.memory_engine.safety import SecretDetectedError
from cognoia.quests.board import MAX_ATTEMPTS, QuestBoard, QuestError, board_summary, quest_action

runner = CliRunner()


def _repo(root: Path) -> Path:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text("def charge(a):\n    return a\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    save_config(root, CognoiaConfig(mode="light", use_vec=False, quest_roles={"qwen-1": "executor", "agy": "verificador"}))
    return root


def test_full_cycle_and_ownership_rules(tmp_path: Path) -> None:
    with QuestBoard(_repo(tmp_path)) as b:
        q = b.post("Fix rounding", actor="claude-code", accept="test_rounding passes", to="executor", priority=1)
        assert (q.id, q.status, q.created_by) == ("Q-001", "open", "claude-code")

        with pytest.raises(QuestError, match="for executor"):
            b.claim(q.id, actor="agy")  # verificador, not executor
        assert b.claim(None, actor="qwen-1").holder == "qwen-1"  # best ready one for its role
        with pytest.raises(QuestError, match="claimed"):
            b.claim(q.id, actor="qwen-1")
        with pytest.raises(QuestError, match="held by qwen-1"):
            b.submit(q.id, actor="agy", result="done")
        with pytest.raises(QuestError, match="needs a result"):
            b.submit(q.id, actor="qwen-1", result=" ")

        b.submit(q.id, actor="qwen-1", result="rounded half up; pytest -k rounding", branch="quest/Q-001")
        with pytest.raises(QuestError, match="someone else"):
            b.approve(q.id, actor="qwen-1")
        done = b.approve(q.id, actor="agy", note="checked")
        assert (done.status, done.branch) == ("done", "quest/Q-001")
        assert [e["event"] for e in b.events(q.id)] == ["post", "claim", "submit", "approve"]


def test_reject_returns_to_holder_and_blocks_after_max_attempts(tmp_path: Path) -> None:
    with QuestBoard(_repo(tmp_path)) as b:
        q = b.post("Add retries", actor="human")
        b.claim(q.id, actor="qwen-1")
        for attempt in range(1, MAX_ATTEMPTS + 1):
            b.submit(q.id, actor="qwen-1", result=f"try {attempt}")
            q = b.reject(q.id, actor="agy", note="test still fails")
            assert q.attempts == attempt
        assert q.status == "blocked"  # a person decides now
        assert b.reopen(q.id, actor="human").status == "open"


def test_expired_lease_goes_back_to_the_board(tmp_path: Path) -> None:
    with QuestBoard(_repo(tmp_path)) as b:
        q = b.post("Profile index", actor="human")
        b.claim(q.id, actor="qwen-1", lease_hours=-1)  # already expired
        assert b.get(q.id).lease_expired
        assert [r.id for r in b.ready_for("claude-code")] == [q.id]
        assert b.claim(q.id, actor="claude-code").holder == "claude-code"
        with pytest.raises(QuestError):
            b.submit(q.id, actor="qwen-1", result="late")


def test_two_agents_racing_for_one_quest_get_it_once(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        b.post("Only one may take this", actor="human")
    winners: list[str] = []
    errors: list[str] = []
    barrier = threading.Barrier(6)

    def grab(name: str) -> None:
        with QuestBoard(root) as board:  # own connection, as separate MCP servers would have
            barrier.wait()
            try:
                board.claim("Q-001", actor=name)
                winners.append(name)
            except QuestError as exc:
                errors.append(str(exc))

    threads = [threading.Thread(target=grab, args=(f"agent-{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(winners) == 1 and len(errors) == 5


def test_secrets_and_cancel_rights(tmp_path: Path) -> None:
    with QuestBoard(_repo(tmp_path)) as b:
        with pytest.raises(SecretDetectedError):
            b.post("Deploy", actor="human", body="use token ghp_" + "a" * 36)
        q = b.post("Spike", actor="claude-code")
        with pytest.raises(QuestError, match="only claude-code"):
            b.cancel(q.id, actor="qwen-1")
        assert b.cancel(q.id, actor="human").status == "cancelled"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git CLI for `worktree add`")
def test_board_is_shared_by_worktrees(tmp_path: Path) -> None:
    (tmp_path / "main").mkdir()
    main = _repo(tmp_path / "main")
    wt = tmp_path / "task"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", "quest/x", str(wt)], check=True, capture_output=True)
    with QuestBoard(main) as b:
        b.post("Seen from every worktree", actor="human")
    with QuestBoard(wt) as b:
        assert [q.title for q in b.list()] == ["Seen from every worktree"]


def test_mcp_tool_appears_with_the_board_and_uses_agent_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    names = {t.name for t in asyncio.run(create_mcp_server(root).list_tools())}
    assert "quest" not in names  # no fixed context cost until the repo uses a board

    with QuestBoard(root) as b:
        b.post("Write tests for charge", actor="human", to="executor")
    names = {t.name for t in asyncio.run(create_mcp_server(root).list_tools())}
    assert "quest" in names

    monkeypatch.setenv("COGNOIA_AGENT", "qwen-1")
    from cognoia.quests.board import resolve_actor

    actor = resolve_actor("qwen-code")
    assert actor == "qwen-1"
    view = quest_action(root, "board", actor=actor)
    assert view["role"] == "executor" and [q["id"] for q in view["ready"]] == ["Q-001"]
    assert quest_action(root, "claim", actor=actor)["holder"] == "qwen-1"
    assert "error" in quest_action(root, "approve", actor=actor, id="Q-001")
    assert quest_action(root, "fly", actor=actor)["error"].startswith("unknown action")


def test_cli_round_trip(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    p = ["--path", str(root)]
    r = runner.invoke(app, ["quest", "post", "Document quests", "--accept", "README has a section", "--to", "local", *p])
    assert r.exit_code == 0 and "Q-001" in r.output
    assert runner.invoke(app, ["quest", "claim", "Q-001", "--as", "local-runner", *p]).exit_code == 1  # not 'local'
    assert runner.invoke(app, ["quest", "claim", "--as", "local", *p]).exit_code == 0
    assert runner.invoke(app, ["quest", "submit", "1", "--as", "local", "-r", "added section", *p]).exit_code == 0
    assert runner.invoke(app, ["quest", "approve", "Q-001", *p]).exit_code == 0  # as human
    shown = runner.invoke(app, ["quest", "show", "Q-001", *p])
    assert "done" in shown.output and "approve" in shown.output
    assert "Document quests" in runner.invoke(app, ["quest", "board", "--all", *p]).output


def test_mcp_client_name_is_the_actor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without COGNOIA_AGENT, the name the client sent at initialize identifies the agent."""
    from fastmcp import Client
    from mcp.types import Implementation

    monkeypatch.delenv("COGNOIA_AGENT", raising=False)
    root = _repo(tmp_path)
    save_config(root, CognoiaConfig(mode="light", use_vec=False, questboard=True))

    async def call() -> dict:
        async with Client(create_mcp_server(root), client_info=Implementation(name="qwen-code", version="1")) as c:
            return (await c.call_tool("quest", {"action": "post", "title": "probe"})).data

    assert asyncio.run(call())["created_by"] == "qwen-code"


def test_session_start_shows_what_waits_on_the_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cognoia.agents.claude_hooks import handle_session_start
    from cognoia.quests.board import QUESTS_FILE, quest_digest

    root = _repo(tmp_path)
    monkeypatch.setenv("COGNOIA_AGENT", "qwen-1")
    assert quest_digest(root) == ""
    assert not (root / ".cognoia" / QUESTS_FILE).exists()  # a digest never creates the board
    with QuestBoard(root) as b:
        b.post("Fix rounding", actor="claude-code", to="executor")
        b.post("Check the docs", actor="claude-code", to="verificador")
        b.claim(b.post("Mine", actor="claude-code").id, actor="qwen-1")
    line = quest_digest(root)
    assert line.startswith("QUESTS: 1 yours (Q-003); 1 ready for qwen-1 (Q-001)") and "Q-002" not in line
    assert line in handle_session_start(root)["text"]


def test_empty_board_says_there_is_nothing_to_do(tmp_path: Path) -> None:
    """A small model called `board` six times in a row on three empty lists (Cline, 2026-12-29)."""
    with QuestBoard(tmp_path) as board:
        empty = board_summary(board, "cline")
        board.post("Add a filter", actor="claude-code")
        busy = board_summary(board, "cline")

    assert "do not call" in empty["note"]
    assert "note" not in busy
