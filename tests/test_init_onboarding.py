"""`cognoia init` sets everything up, refreshes it on re-run, and lists what only the user can do."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.agents.setup import SKILL_PATH
from cognoia.ast_engine.indexer import INDEX_FORMAT_VERSION, index_repository
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB

runner = CliRunner()


def _repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])


def test_first_init_configures_claude_code_and_lists_user_steps(tmp_path: Path) -> None:
    _repo(tmp_path)
    res = runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output

    assert (tmp_path / ".claude" / "skills" / "cognoia" / "SKILL.md").exists()
    assert "cognoia" in (tmp_path / ".mcp.json").read_text(encoding="utf-8")
    assert "cognoia hook" in (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")

    out = " ".join(res.output.split())
    assert "Agent setup up to date: claudecode" in out
    assert "Open a NEW Claude Code session" in out and "/mcp" in out
    # absolute paths must not be committed: init ignores them itself now (ADR-087)
    assert "Add to .gitignore" not in out
    assert ".mcp.json" in (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "cognoia init --mode standard" in out  # how to turn semantic search on


def test_agent_none_skips_agent_setup(tmp_path: Path) -> None:
    _repo(tmp_path)
    res = runner.invoke(app, ["init", "--no-vec", "--agent", "none", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert not (tmp_path / ".mcp.json").exists()
    assert "No agent configured" in res.output


def test_reinit_refreshes_an_outdated_skill_and_keeps_user_choices(tmp_path: Path) -> None:
    _repo(tmp_path)
    p = ["--path", str(tmp_path)]
    assert runner.invoke(app, ["init", "--no-vec", *p]).exit_code == 0
    skill = tmp_path / ".claude" / "skills" / "cognoia" / "SKILL.md"
    skill.write_text("old skill from a previous version", encoding="utf-8")
    (tmp_path / ".gitignore").write_text(
        (tmp_path / ".gitignore").read_text(encoding="utf-8") + ".mcp.json\n.claude/settings.json\n", encoding="utf-8"
    )

    res = runner.invoke(app, ["init", *p])
    assert res.exit_code == 0, res.output
    assert skill.read_text(encoding="utf-8") == SKILL_PATH.read_text(encoding="utf-8")
    out = " ".join(res.output.split())
    assert "already initialized" in out and "mode=light" in out  # --no-vec choice kept
    assert "Add to .gitignore" not in out  # already ignored now


def test_outdated_index_format_is_rebuilt_automatically(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_meta("index_format") == INDEX_FORMAT_VERSION
        db.set_meta("index_format", "0")  # an index built by an older version

    summary = index_repository(tmp_path, full=False, enable_vec=False)
    assert summary.rebuilt_for_new_format
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_meta("index_format") == INDEX_FORMAT_VERSION
    assert not index_repository(tmp_path, full=False, enable_vec=False).rebuilt_for_new_format


def test_upgrade_recommendation_depends_on_the_project() -> None:
    from cognoia.agents.onboarding import upgrade_reasons

    assert upgrade_reasons(40, {"docs": 2, "names": 30, "pt_names": 0}) == []
    big_pt = upgrade_reasons(1199, {"docs": 80, "notebook_cells": 20, "names": 400, "pt_names": 200})
    assert len(big_pt) == 3
