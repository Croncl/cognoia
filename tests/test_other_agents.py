"""Qwen Code and Codex setup, and the guard understanding Gemini/Qwen tool names."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from cognoia.agents.claude_hooks import handle_pre_tool_use
from cognoia.agents.onboarding import configured_agents
from cognoia.agents.setup import remove_agent_config, setup_agent


def test_qwen_setup_registers_mcp_hooks_skill_and_is_removed(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    settings = root / ".qwen" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"model": {"name": "qwen3-coder"}, "mcpServers": {"other": {"command": "x"}}}))

    setup_agent(root, "qwen")
    setup_agent(root, "qwen")  # idempotent
    data = json.loads(settings.read_text())
    assert data["mcpServers"]["cognoia"]["args"] == ["mcp", "--path", str(root)]
    assert set(data["hooks"]) == {"SessionStart", "UserPromptSubmit", "PreToolUse"}
    assert all(len(v) == 1 for v in data["hooks"].values())
    assert "run_shell_command" in data["hooks"]["PreToolUse"][0]["matcher"]
    assert (root / ".qwen" / "skills" / "cognoia" / "SKILL.md").is_file()
    assert "COGNOIA START" in (root / "AGENTS.md").read_text()
    assert configured_agents(root) == ["qwen"]

    remove_agent_config(root)
    left = json.loads(settings.read_text())
    assert left == {"model": {"name": "qwen3-coder"}, "mcpServers": {"other": {"command": "x"}}}
    assert not (root / ".qwen" / "skills").exists() and not (root / "AGENTS.md").exists()


def test_codex_setup_writes_project_mcp_config_keeping_user_tables(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    cfg = root / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text('model = "gpt-5"\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n')

    setup_agent(root, "codex")
    data = tomllib.loads(cfg.read_text())
    assert data["model"] == "gpt-5" and data["mcp_servers"]["docs"]["command"] == "docs-mcp"
    assert data["mcp_servers"]["cognoia"] == {"command": "cognoia", "args": ["mcp", "--path", str(root)]}
    assert configured_agents(root) == ["codex"]  # not mistaken for Antigravity

    remove_agent_config(root)
    assert tomllib.loads(cfg.read_text()) == {"model": "gpt-5", "mcp_servers": {"docs": {"command": "docs-mcp"}}}


def test_codex_setup_never_overwrites_an_unparsable_config(tmp_path: Path) -> None:
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text("this is = = not toml")
    setup_agent(tmp_path, "codex")
    assert cfg.read_text() == "this is = = not toml"


def test_guard_understands_gemini_and_qwen_tool_names(tmp_path: Path) -> None:
    (tmp_path / ".cognoia").mkdir()
    res = handle_pre_tool_use(tmp_path, "grep_search", {"pattern": "parse"})
    assert res["decision"] == "advise"
    res = handle_pre_tool_use(tmp_path, "run_shell_command", {"command": "grep -rn parse src/"})
    assert res["decision"] == "advise"


def test_claudecode_cg_command_runs_on_sonnet_at_low_effort(tmp_path: Path) -> None:
    # ADR-051: `/cg` is a graph lookup, so it asks for low effort for its turn
    setup_agent(tmp_path, "claudecode")
    text = (tmp_path / ".claude" / "commands" / "cg.md").read_text(encoding="utf-8")
    front = text.split("---")[1]
    assert "model: sonnet" in front
    assert "effort: low" in front
