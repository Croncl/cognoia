"""Headless quest runner (ADR-074): worktree per quest, agent CLI, commit, tests, submit."""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.quest_runner import RunnerError, agent_argv, run_quest
from cognoia.quests import QuestBoard

runner = CliRunner()

# Fake agent: reads the mission (file argument or stdin), appends a line to notes.txt.
AGENT = """
import sys, pathlib
text = pathlib.Path(sys.argv[1]).read_text() if len(sys.argv) > 1 else sys.stdin.read()
first = [l for l in text.splitlines() if l.startswith('# ')][0]
with open('notes.txt', 'a') as f:
    f.write(first + ('  (after review)' if 'sent the previous attempt back' in text else '') + '\\n')
pathlib.Path('__pycache__').mkdir(exist_ok=True)
pathlib.Path('__pycache__/x.pyc').write_bytes(b'junk')
pathlib.Path('.env').write_text('TOKEN=x')
print('summary: wrote notes.txt')
"""
NOOP_AGENT = "print('nothing to do')"


def _repo(root: Path) -> Path:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text("def charge(a):\n    return a\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    save_config(root, CognoiaConfig(mode="light", use_vec=False))
    return root


def _script(tmp: Path, name: str, code: str) -> str:
    path = tmp / name
    path.write_text(code, encoding="utf-8")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def test_quest_done_in_its_own_worktree_and_submitted(tmp_path: Path) -> None:
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT) + " {prompt_file}"
    with QuestBoard(root) as b:
        b.post("Write the notes", actor="claude-code", accept="notes.txt exists", to="local")
        b.post("For someone else", actor="claude-code", to="qwen-1")

    out = run_quest(root, agent_cmd=agent, test_cmd=f"{shlex.quote(sys.executable)} -c 'print(42)'")
    assert out is not None and (out.quest, out.status, out.branch) == ("Q-001", "review", "quest/Q-001")
    assert out.worktree == root / ".cognoia" / "worktrees" / "Q-001"
    assert (out.worktree / "notes.txt").read_text() == "# Write the notes\n"
    assert not (root / "notes.txt").exists()  # the checkout people work in is untouched
    committed = _git(root, "show", "--name-only", "--format=", "quest/Q-001").split()
    assert committed == ["notes.txt"]  # no cache, no .env
    assert ".cognoia/worktrees" not in _git(root, "status", "--porcelain", "--untracked-files=all")

    with QuestBoard(root) as b:
        q = b.get("Q-001")
        assert (q.status, q.holder, q.branch) == ("review", "local", "quest/Q-001")
        assert "passed" in (q.result or "") and "summary: wrote notes.txt" in (q.result or "")
        assert b.get("Q-002").status == "open"  # not posted to local
    assert run_quest(root, agent_cmd=agent) is None  # nothing else for the runner


def test_rejected_quest_is_redone_on_the_same_branch_with_the_review_note(tmp_path: Path) -> None:
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT)  # no placeholder: the mission goes to stdin
    with QuestBoard(root) as b:
        b.post("Write the notes", actor="claude-code", to="local")
    run_quest(root, agent_cmd=agent, test_cmd="")
    with QuestBoard(root) as b:
        b.reject("Q-001", actor="claude-code", note="add a line about the review")

    out = run_quest(root, agent_cmd=agent, test_cmd="false")
    assert out is not None and out.status == "review" and out.tests_exit == 1
    assert (out.worktree / "notes.txt").read_text().splitlines() == [
        "# Write the notes", "# Write the notes  (after review)"]
    with QuestBoard(root) as b:
        q = b.get("Q-001")
        assert q.attempts == 1 and "FAILED (exit 1)" in (q.result or "")


def test_agent_that_changes_nothing_blocks_the_quest(tmp_path: Path) -> None:
    root = _repo(tmp_path / "proj")
    with QuestBoard(root) as b:
        b.post("Impossible", actor="claude-code", to="local")
    out = run_quest(root, agent_cmd=_script(tmp_path, "noop.py", NOOP_AGENT), test_cmd="")
    assert out is not None and out.status == "blocked"
    with QuestBoard(root) as b:
        q = b.get("Q-001")
        assert q.status == "blocked"
        assert "changed nothing" in b.events("Q-001")[-1]["note"]


def test_runner_needs_an_agent_command(tmp_path: Path) -> None:
    root = _repo(tmp_path / "proj")
    with pytest.raises(RunnerError, match="quest_agent_cmd"):
        run_quest(root)


def test_agent_argv_placeholders(tmp_path: Path) -> None:
    f = tmp_path / "p.md"
    assert agent_argv("qwen --yolo -p {prompt}", "do it now", f) == (["qwen", "--yolo", "-p", "do it now"], None)
    assert agent_argv("aider --message-file {prompt_file}", "x", f) == (["aider", "--message-file", str(f)], None)
    assert agent_argv("opencode run", "x", f) == (["opencode", "run"], "x")


def test_cli_run_and_clean(tmp_path: Path) -> None:
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT) + " {prompt_file}"
    res = runner.invoke(app, ["quest", "post", "Write the notes", "--to", "local", "--path", str(root)])
    assert res.exit_code == 0, res.output
    res = runner.invoke(app, ["quest", "run", "--agent", agent, "--test", "", "--path", str(root)],
                        env={"COGNOIA_AGENT": ""})
    assert res.exit_code == 0, res.output
    assert "Q-001 -> review" in res.output
    res = runner.invoke(app, ["quest", "clean", "Q-001", "--delete-branch", "--path", str(root)])
    assert res.exit_code == 0, res.output
    assert not (root / ".cognoia" / "worktrees" / "Q-001").exists()
    assert "quest/Q-001" not in _git(root, "branch")
