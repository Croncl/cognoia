"""`cognoia setup antigravity` registers the MCP server in Antigravity's global mcp_config.json."""

from __future__ import annotations

import json
import os
from pathlib import Path

from cognoia.agents.setup import remove_agent_config, setup_agent


def _config() -> dict:
    return json.loads(Path(os.environ["COGNOIA_ANTIGRAVITY_MCP_CONFIG"]).read_text(encoding="utf-8"))


def test_registers_keeps_others_and_supports_several_projects(tmp_path: Path) -> None:
    cfg = Path(os.environ["COGNOIA_ANTIGRAVITY_MCP_CONFIG"])
    cfg.write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}}), encoding="utf-8")
    a, b = tmp_path / "alpha", tmp_path / "beta"
    a.mkdir()
    b.mkdir()

    setup_agent(a, "antigravity")
    setup_agent(a, "antigravity")  # idempotent
    setup_agent(b, "antigravity")
    servers = _config()["mcpServers"]
    assert servers["github"] == {"command": "gh-mcp"}
    assert servers["cognoia"]["args"] == ["mcp", "--path", str(a.resolve())]
    assert servers["cognoia-beta"]["args"] == ["mcp", "--path", str(b.resolve())]
    assert len(servers) == 3

    remove_agent_config(a)
    assert set(_config()["mcpServers"]) == {"github", "cognoia-beta"}
    remove_agent_config(b)
    assert _config() == {"mcpServers": {"github": {"command": "gh-mcp"}}}
