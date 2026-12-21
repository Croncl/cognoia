"""`cognoia setup` keeps user config, and `cognoia uninstall` removes only what Cognoia added."""

from __future__ import annotations

import json
from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.agents.setup import SUPPORTED_AGENTS
from cognoia.cli import app
from cognoia.cli.project import BACKUP_FILE

runner = CliRunner()

USER_HOOK = {"hooks": [{"type": "command", "command": "echo user-session-start"}]}
USER_MCP = {"command": "other-server"}


def _make_repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])


def _seed_user_config(root: Path) -> None:
    (root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# My rules\n\nBe nice.\n", encoding="utf-8")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": USER_MCP}}), encoding="utf-8")
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"SessionStart": [USER_HOOK]}}),
        encoding="utf-8",
    )
    hook = root / ".git" / "hooks" / "post-commit"
    hook.write_text("#!/usr/bin/env bash\necho user-post-commit\n", encoding="utf-8")


def test_setup_keeps_user_hooks_and_uninstall_restores_project(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    _seed_user_config(tmp_path)
    code_before = (tmp_path / "app.py").read_text(encoding="utf-8")
    p = ["--path", str(tmp_path)]

    assert runner.invoke(app, ["init", "--no-vec", *p]).exit_code == 0
    for agent in SUPPORTED_AGENTS:
        res = runner.invoke(app, ["setup", agent, *p])
        assert res.exit_code == 0, res.output
    assert runner.invoke(app, ["hooks", "git", "install", *p]).exit_code == 0
    res = runner.invoke(
        app, ["remember", "--kind", "gotcha", "--title", "Keep me", "--body", "x >= 0", *p]
    )
    assert res.exit_code == 0, res.output

    # setup adds its hook next to the user's instead of replacing it
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert USER_HOOK in settings["hooks"]["SessionStart"]
    assert len(settings["hooks"]["SessionStart"]) == 2

    # without --yes it asks and aborts on "no"
    res = runner.invoke(app, ["uninstall", *p], input="n\n")
    assert res.exit_code == 1
    assert (tmp_path / ".cognoia").is_dir()

    res = runner.invoke(app, ["uninstall", "--yes", *p])
    assert res.exit_code == 0, res.output

    # Cognoia is gone
    assert not (tmp_path / ".cognoia").exists()
    for gone in (".claude/skills", ".agents", ".gemini", ".agent", ".cursor"):
        assert not (tmp_path / gone).exists(), gone
    assert "cognoia" not in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert "COGNOIA" not in (tmp_path / ".git" / "hooks" / "post-commit").read_text(encoding="utf-8")

    # the user's own config survives untouched
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == code_before
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "node_modules/\n"
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "# My rules\n\nBe nice.\n"
    assert json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8")) == {
        "mcpServers": {"other": USER_MCP}
    }
    assert json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")) == {
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"SessionStart": [USER_HOOK]},
    }
    assert "user-post-commit" in (tmp_path / ".git" / "hooks" / "post-commit").read_text(encoding="utf-8")

    # memories were backed up before the folder was deleted
    backup = (tmp_path / BACKUP_FILE).read_text(encoding="utf-8").splitlines()
    assert len(backup) == 1 and "Keep me" in backup[0]


def test_uninstall_on_clean_project_is_a_noop(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    res = runner.invoke(app, ["uninstall", "--yes", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "Nothing to remove" in res.output
    assert sorted(p.name for p in tmp_path.iterdir()) == [".git", "app.py"]


def test_setup_writes_the_full_packaged_skill(tmp_path: Path) -> None:
    from cognoia.agents.setup import SKILL_PATH

    _make_repo(tmp_path)
    assert runner.invoke(app, ["setup", "claudecode", "--path", str(tmp_path)]).exit_code == 0
    written = (tmp_path / ".claude" / "skills" / "cognoia" / "SKILL.md").read_text(encoding="utf-8")
    assert written == SKILL_PATH.read_text(encoding="utf-8")
    assert "Memory Protocol" in written and "session_summary" in written


def test_claude_md_block_is_added_refreshed_and_removed_cleanly(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    claude_md = tmp_path / "CLAUDE.md"
    user_text = "# Project rules\n\nAlways answer in Portuguese.\n"
    claude_md.write_text(user_text, encoding="utf-8")
    p = ["--path", str(tmp_path)]

    assert runner.invoke(app, ["setup", "claudecode", *p]).exit_code == 0
    text = claude_md.read_text(encoding="utf-8")
    assert text.startswith(user_text) and "mcp__cognoia__query_brain" in text

    # an outdated block (older version) is refreshed in place, never duplicated
    claude_md.write_text(
        text.replace("mcp__cognoia__query_brain(question)", "old wording"), encoding="utf-8"
    )
    assert runner.invoke(app, ["setup", "claudecode", *p]).exit_code == 0
    text = claude_md.read_text(encoding="utf-8")
    assert text.count("<!-- COGNOIA START -->") == 1 and "old wording" not in text

    assert runner.invoke(app, ["uninstall", "--yes", "--keep-data", *p]).exit_code == 0
    assert claude_md.read_text(encoding="utf-8") == user_text


def test_cg_command_is_created_respects_user_command_and_is_removed(tmp_path: Path) -> None:
    from cognoia.agents.claude_hooks import handle_session_start

    _make_repo(tmp_path)
    p = ["--path", str(tmp_path)]
    assert runner.invoke(app, ["init", "--no-vec", *p]).exit_code == 0
    cg = tmp_path / ".claude" / "commands" / "cg.md"
    text = cg.read_text(encoding="utf-8")
    assert "$ARGUMENTS" in text and "mcp__cognoia__query_brain" in text
    assert "/cg" in handle_session_start(tmp_path)["notice"]

    assert runner.invoke(app, ["uninstall", "--yes", "--keep-data", *p]).exit_code == 0
    assert not cg.exists()

    # a user's own /cg command is never overwritten nor removed
    cg.parent.mkdir(parents=True, exist_ok=True)
    cg.write_text("my own command: $ARGUMENTS\n", encoding="utf-8")
    assert runner.invoke(app, ["setup", "claudecode", *p]).exit_code == 0
    assert cg.read_text(encoding="utf-8") == "my own command: $ARGUMENTS\n"
    assert runner.invoke(app, ["uninstall", "--yes", "--keep-data", *p]).exit_code == 0
    assert cg.read_text(encoding="utf-8") == "my own command: $ARGUMENTS\n"
