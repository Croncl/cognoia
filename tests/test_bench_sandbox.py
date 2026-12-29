"""The benchmark's sessions must not reach the user's notes (they did on 2026-12-29)."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "benchmarks" / "agentic"
sys.path.insert(0, str(BENCH))

import run
import seed

needs_bwrap = pytest.mark.skipif(
    not shutil.which("bwrap")
    or subprocess.run(["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True, check=False).returncode != 0,
    reason="needs a working bwrap",
)


@needs_bwrap
@pytest.mark.parametrize("arm", ["notes", "cognoia"])
def test_sandbox_hides_user_notes_and_checks(tmp_path: Path, arm: str) -> None:
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "real" / "memory").mkdir(parents=True)
    (home / ".claude" / "projects" / "real" / "memory" / "note.md").write_text("secret")
    (home / ".claude" / "CLAUDE.md").write_text("use cognoia")
    wd = tmp_path / "work" / "w0"
    wd.mkdir(parents=True)
    script = (f"cat {home}/.claude/CLAUDE.md; ls {home}/.claude/projects; "
              f"ls {BENCH}/checks 2>/dev/null; echo kept > {home}/.claude/projects/own; pwd")

    out = subprocess.run([*run.sandbox(wd, arm, home), "sh", "-c", script],
                         capture_output=True, text=True, check=False).stdout

    assert out.strip() == str(wd)   # nothing but the last command
    assert (wd.with_name("w0-claude-projects") / "own").read_text() == "kept\n"   # its own memory persists
    assert not (home / ".claude" / "projects" / "own").exists()


@pytest.mark.parametrize("scenario", ["dpi", "margin"])
def test_seed_replaces_the_old_rule(scenario: str) -> None:
    items = seed.decisions(scenario)
    assert len(items) == 200
    assert [i for i, (_, _, replaced) in enumerate(items) if replaced is not None] == [140]
    assert items[140][2] == 50


def test_session_cut_by_the_plan_limit_is_not_recorded() -> None:
    cut = {"tokens": 308301, "is_error": True, "answer": "You've hit your 5-hour limit · resets 10:40am", "exit": 1}
    with pytest.raises(run.Stop):
        run._checked(cut)
    assert run._checked({"tokens": 10, "is_error": False, "answer": "you hit your target", "exit": 0})


def test_every_arm_gets_the_same_tools_and_only_cognoia_its_source(tmp_path: Path) -> None:
    repo = BENCH.parents[1]
    notes = run.sandbox(tmp_path / "n", "notes", tmp_path)
    cognoia = run.sandbox(tmp_path / "c", "cognoia", tmp_path)

    assert str(repo / "src") not in notes and str(repo / "src") in cognoia
    if (repo / ".venv").is_dir():
        assert str(repo / ".venv") in notes and str(repo / ".venv") in cognoia
