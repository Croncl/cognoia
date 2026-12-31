"""The lead reviews by default, mission types, fallback runners and `quest setup` (ADR-099)."""

from __future__ import annotations

import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import CognoiaConfig, QuestAgent, load_config, save_config, user_config_path
from cognoia.quests.board import QuestBoard, quest_action
from cognoia.quests.checks import uncommitted_warning
from cognoia.quests.runner import refuse_claude_in_cline, run_quest, with_model

# Fake agent: appends its argument to work.txt and exits with the given code.
AGENT = """
import sys, pathlib
sys.stdin.read()
if sys.argv[1] != '-':
    with open('work.txt', 'a') as f:
        f.write(sys.argv[1] + '\\n')
print('error: Rate limit exceeded' if sys.argv[2] != '0' else 'done')
sys.exit(int(sys.argv[2]))
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@x", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout


def _project(tmp_path: Path, **config: object) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("x = 1\n")
    (root / ".gitignore").write_text(".cognoia/\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    save_config(root, CognoiaConfig(mode="light", use_vec=False, **config))  # type: ignore[arg-type]
    return root


def _agent(tmp_path: Path, word: str, code: int, **entry: object) -> QuestAgent:
    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    return QuestAgent(cmd=shlex.join([sys.executable, str(script), word, str(code)]), **entry)  # type: ignore[arg-type]


def _cli(*args: str) -> str:
    res = CliRunner().invoke(app, ["quest", *args], env={"COGNOIA_AGENT": ""})
    assert res.exit_code == 0, res.output
    return res.output


@pytest.mark.parametrize(("cross", "expected"), [(False, "claude-code"), (True, "b")])
def test_the_lead_reviews_unless_cross_review_is_on(tmp_path: Path, cross: bool, expected: str) -> None:
    root = _project(tmp_path, quest_cross_review=cross,
                    quest_agents={"a": QuestAgent("x", reviewed_by="b"), "b": QuestAgent("x")})
    with QuestBoard(root) as board:
        board.post("Work", actor="human")
        board.claim("Q-001", actor="a")
        assert board.reviewers(board.get("Q-001")) == [expected]


def test_a_mission_type_says_who_does_it(tmp_path: Path) -> None:
    root = _project(tmp_path, quest_types={"codigo": "cline-local", "blender": "cline-nuvem"})
    _cli("post", "A", "--type", "codigo", "--path", str(root))
    _cli("post", "B", "--type", "codigo", "--to", "codex", "--path", str(root))
    quest_action(root, "post", actor="claude-code", title="C", to="blender")
    with QuestBoard(root) as board:
        assert [q.to for q in board.list()] == ["cline-local", "codex", "cline-nuvem"]
    bad = CliRunner().invoke(app, ["quest", "post", "D", "--type", "nope", "--path", str(root)])
    assert bad.exit_code == 1 and "codigo, blender" in bad.output


def test_a_failed_agent_hands_the_quest_and_its_work_to_the_fallback(tmp_path: Path) -> None:
    root = _project(tmp_path, quest_agents={
        "free": _agent(tmp_path, "half", 1, fallback="paid"),
        "paid": _agent(tmp_path, "rest", 0),
    })
    with QuestBoard(root) as board:
        board.post("Work", actor="human", to="free")
    first = run_quest(root, actor="free", target="free", test_cmd="")
    assert first is not None and first.status == "open"
    with QuestBoard(root) as board:
        assert (board.get("Q-001").to, board.get("Q-001").holder) == ("paid", None)
    second = run_quest(root, actor="paid", target="paid", test_cmd="")
    assert second is not None and second.status == "review"
    assert _git(root, "show", "quest/Q-001:work.txt") == "half\nrest\n"
    assert "Another runner stopped" in (root / ".cognoia/worktrees/Q-001.prompt.md").read_text()


def test_fallbacks_do_not_loop(tmp_path: Path) -> None:
    root = _project(tmp_path, quest_agents={
        "a": _agent(tmp_path, "-", 1, fallback="b"),
        "b": _agent(tmp_path, "-", 1, fallback="a"),
    })
    with QuestBoard(root) as board:
        board.post("Work", actor="human", to="a")
    assert run_quest(root, actor="a", target="a", test_cmd="").status == "open"  # type: ignore[union-attr]
    assert run_quest(root, actor="b", target="b", test_cmd="").status == "blocked"  # type: ignore[union-attr]


def test_success_without_changes_still_blocks(tmp_path: Path) -> None:
    root = _project(tmp_path, quest_agents={"a": _agent(tmp_path, "-", 0, fallback="b")})
    with QuestBoard(root) as board:
        board.post("Work", actor="human", to="a")
    assert run_quest(root, actor="a", target="a", test_cmd="").status == "blocked"  # type: ignore[union-attr]


def test_uncommitted_work_is_reported(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert uncommitted_warning(root) == ""
    (root / "a.py").write_text("x = 2\n")
    (root / "new.py").write_text("")
    assert "2 uncommitted change(s) (a.py, new.py)" in uncommitted_warning(root)
    assert "uncommitted change" in _cli("post", "A", "--path", str(root))


def test_setup_writes_both_parts_once_and_keeps_what_is_there(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "CLAUDE.md").write_text("# Mine\n")
    out = _cli("setup", "--path", str(root))
    machine = tomllib.loads(user_config_path().read_text())["quest_agents"]
    assert set(machine) == {"cline-local", "cline-nuvem", "cline-gratis"}
    assert machine["cline-gratis"]["write_dirs"] == machine["cline-nuvem"]["write_dirs"]
    for name, entry in machine.items():
        refuse_claude_in_cline(with_model(entry["cmd"], entry["model"] or "some/model")), name
    assert load_config(root).quest_types == {"codigo": "cline-local", "pesada": "cline-nuvem"}
    assert "choose a model for cline-local, cline-nuvem" in out
    rules = (root / "CLAUDE.md").read_text()
    assert rules.startswith("# Mine") and "`--type pesada` -> `cline-nuvem`" in rules

    before = user_config_path().read_text()
    _cli("setup", "--type", "blender=cline-nuvem", "--path", str(root))
    assert user_config_path().read_text() == before
    assert load_config(root).quest_types["blender"] == "cline-nuvem"
    again = (root / "CLAUDE.md").read_text()
    assert again.count("COGNOIA QUESTS START") == 1 and "`--type blender`" in again
