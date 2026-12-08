"""`cognoia setup antigravity` writes workspace customizations under `.agents/`."""

from __future__ import annotations

import json
import os
from pathlib import Path

from cognoia.agents.setup import remove_agent_config, setup_agent


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_workspace_mcp_config_skill_and_agents_md(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / ".agents").mkdir(parents=True)
    cfg = root / ".agents" / "mcp_config.json"
    cfg.write_text(json.dumps({"mcpServers": {"github": {"command": "gh-mcp"}}}), encoding="utf-8")

    setup_agent(root, "antigravity")
    setup_agent(root, "antigravity")  # idempotent
    servers = _read(cfg)["mcpServers"]
    assert servers == {
        "github": {"command": "gh-mcp"},
        "cognoia": {"command": "cognoia", "args": ["mcp", "--path", str(root.resolve())]},
    }
    assert (root / ".agents" / "skills" / "cognoia" / "SKILL.md").is_file()
    assert "COGNOIA START" in (root / "AGENTS.md").read_text(encoding="utf-8")

    remove_agent_config(root)
    assert _read(cfg) == {"mcpServers": {"github": {"command": "gh-mcp"}}}
    assert not (root / ".agents" / "skills").exists()
    assert not (root / "AGENTS.md").exists()


def test_setup_cleans_entry_left_in_legacy_global_file(tmp_path: Path) -> None:
    root = (tmp_path / "proj").resolve()
    root.mkdir()
    legacy = Path(os.environ["COGNOIA_ANTIGRAVITY_MCP_CONFIG"])
    legacy.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "other": {"command": "x"},
                    "cognoia": {"command": "cognoia", "args": ["mcp", "--path", str(root)]},
                    "cognoia-elsewhere": {"command": "cognoia", "args": ["mcp", "--path", "/elsewhere"]},
                }
            }
        ),
        encoding="utf-8",
    )
    setup_agent(root, "antigravity")
    assert set(_read(legacy)["mcpServers"]) == {"other", "cognoia-elsewhere"}
