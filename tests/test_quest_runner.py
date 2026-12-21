"""Headless quest runner (ADR-074): worktree per quest, agent CLI, commit, tests, submit."""

from __future__ import annotations

import shlex
import subprocess
import sys
import time
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, QuestAgent, save_config
from cognoia.quests.board import QuestBoard
from cognoia.quests.runner import RunnerError, _run, agent_argv, agent_of_note, model_of, run_quest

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


def test_prompt_respects_the_models_context_window(tmp_path: Path) -> None:
    """A small model (quest_context_tokens) gets file sizes and slice-reading rules; others do not."""
    root = _repo(tmp_path / "proj")
    (root / "big.py").write_text("".join(f"def f{i}():\n    return {i}\n\n" for i in range(2000)), encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=T", "-c", "user.email=t@x", "commit", "-qm", "big")
    agent = _script(tmp_path, "agent.py", AGENT) + " {prompt_file}"
    prompt_file = root / ".cognoia" / "worktrees" / "Q-001.prompt.md"
    with QuestBoard(root) as b:
        b.post("Fix f7", actor="claude", to="local", targets=["big.py", "billing.py"])

    run_quest(root, agent_cmd=agent, context_tokens=32768)
    text = prompt_file.read_text(encoding="utf-8")
    assert "may not be available here" in text  # tool names are not code to look for (ADR-088)
    assert "## Context budget" in text and "32768 tokens" in text
    assert "- big.py: 6000 lines" in text and "read it in slices" in text
    assert "- billing.py: 2 lines" in text and "billing.py: 2 lines, ~" in text
    assert "Do not run the whole test suite" in text

    with QuestBoard(root) as b:
        b.post("Fix f8", actor="claude", to="local", targets=["big.py"])
    run_quest(root, agent_cmd=agent)  # no window configured: no budget section
    assert "Context budget" not in (root / ".cognoia" / "worktrees" / "Q-002.prompt.md").read_text()


def test_agent_output_survives_a_timeout_and_its_children_are_killed(tmp_path: Path) -> None:
    """An agent killed on timeout used to leave no output; qwen-code also leaves node children."""
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time\n"
        "print('read benchmarks/agentic/run.py', flush=True)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    log = tmp_path / "Q-009.log"
    code, out = _run([sys.executable, "-c", script], tmp_path, timeout_s=2, stdin=None, env={}, log=log)

    assert code is None
    assert "read benchmarks/agentic/run.py" in out and "stopped after" in out
    assert log.read_text() == out
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while Path(f"/proc/{child}").exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not Path(f"/proc/{child}").exists() or "Z" in Path(f"/proc/{child}/stat").read_text().split()[2]


def test_tests_do_not_run_as_the_agent(tmp_path: Path) -> None:
    """COGNOIA_AGENT=local leaked into the test command, so 'as human' steps in tests acted as local."""
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT) + " {prompt_file}"
    with QuestBoard(root) as b:
        b.post("Write the notes", actor="claude-code", to="local")
    probe = "import os; print('AGENT=' + os.environ.get('COGNOIA_AGENT', '-'), 'QUEST=' + os.environ.get('COGNOIA_QUEST', '-'))"

    run_quest(root, agent_cmd=agent, test_cmd=f"{shlex.quote(sys.executable)} -c {shlex.quote(probe)}")
    with QuestBoard(root) as b:
        assert "AGENT=- QUEST=-" in (b.get("Q-001").result or "")


def test_named_agent_takes_quests_posted_to_it(tmp_path: Path) -> None:
    """[quest_agents.codex] replaces quest_agent_cmd and quest_context_tokens for --to codex (ADR-077)."""
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT)  # no placeholder: the mission goes to stdin
    save_config(root, CognoiaConfig(mode="light", use_vec=False, quest_agent_cmd="false-local-agent",
                                    quest_context_tokens=32768,
                                    quest_agents={"codex": QuestAgent(cmd=agent, model="gpt-test")}))
    with QuestBoard(root) as b:
        b.post("For the local model", actor="claude-code", to="local")
        b.post("Write the notes", actor="claude-code", to="codex")

    out = run_quest(root, actor="codex", target="codex", test_cmd="")
    assert out is not None and (out.quest, out.status) == ("Q-002", "review")
    prompt = (root / ".cognoia" / "worktrees" / "Q-002.prompt.md").read_text()
    assert "Your context window is" not in prompt  # the local window is not inherited
    with QuestBoard(root) as b:
        assert (b.get("Q-002").holder, b.get("Q-001").status) == ("codex", "open")
        started = [agent_of_note(e["note"]) for e in b.events("Q-002") if agent_of_note(e["note"])]
    assert started == [(Path(sys.executable).name, "gpt-test")]


def test_model_of_reads_the_model_flag() -> None:
    assert model_of("qwen --yolo -m qwen3.5-4b-32k:latest {prompt}") == "qwen3.5-4b-32k:latest"
    assert model_of("codex exec --model=gpt-5 -") == "gpt-5"
    assert model_of("codex exec -") == ""
    assert agent_of_note("runner: agent started in quest/Q-1 (agent qwen)") == ("qwen", "")
    assert agent_of_note("review note (agent x)") is None


def test_quest_posted_to_several_models_goes_to_whichever_runs(tmp_path: Path) -> None:
    """`--to local-27b,local-9b`: either runner may take it; `--as local-9b --to local` runs
    local-9b's own command on the quests posted to the shared local role."""
    root = _repo(tmp_path / "proj")
    agent = _script(tmp_path, "agent.py", AGENT)
    save_config(root, CognoiaConfig(mode="light", use_vec=False, quest_agent_cmd="false-local-agent",
                                    quest_roles={"local-9b": "local"},
                                    quest_agents={"local-9b": QuestAgent(cmd=agent, model="qwen-9b")}))
    with QuestBoard(root) as b:
        q1 = b.post("Either model", actor="claude-code", to=" local-27b , local-9b ")
        b.post("Shared local role", actor="claude-code", to="local")
        b.post("Only the big one", actor="claude-code", to="local-27b")
        assert q1.to == "local-27b,local-9b"
        assert [q.id for q in b.ready_for("local-9b")] == ["Q-001", "Q-002"]

    first = run_quest(root, actor="local-9b", target="local-9b", test_cmd="")
    second = run_quest(root, actor="local-9b", target="local", test_cmd="")
    assert first is not None and second is not None
    assert (first.quest, second.quest) == ("Q-001", "Q-002")
    with QuestBoard(root) as b:
        assert b.get("Q-003").status == "open"
        models = [agent_of_note(e["note"]) for e in b.events("Q-002") if agent_of_note(e["note"])]
    assert models == [(Path(sys.executable).name, "qwen-9b")]
