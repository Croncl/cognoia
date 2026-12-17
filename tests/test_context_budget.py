"""Fixed context cost: what every session pays before the agent does anything.

Ceilings may only go DOWN. If a change lowers the measured size, lower the ceiling
in the same commit; if it raises it, shorten the text instead of raising the ceiling.
Measured as characters of the JSON the MCP client receives (chars/4 ~ tokens).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from cognoia.agents.mcp_server import create_mcp_server

TOOLS_CEILING_CHARS = 5459  # 8 tool schemas, 2026-12-15 (sources tool + source param, ADR-054); 4603 with 7 tools
QUEST_TOOL_CEILING_CHARS = 927  # quest tool schema, 2026-12-17 (ADR-073)
SKILL_CEILING_CHARS = 5148  # SKILL.md, measured 2026-12-12 (doc/PDF chunk text note)

SKILL = Path(__file__).resolve().parents[1] / "src" / "cognoia" / "agents" / "SKILL.md"


def test_tool_schemas_fit_ceiling(tmp_path: Path) -> None:
    tools = asyncio.run(create_mcp_server(tmp_path).list_tools())
    # `meta` (_meta) goes to the client, not to the model: it is not part of the fixed cost.
    sizes = {t.name: len(json.dumps(t.to_mcp_tool().model_dump(exclude_none=True, exclude={"meta"})))
             for t in tools}
    assert len(sizes) == 8
    assert sum(sizes.values()) <= TOOLS_CEILING_CHARS, sizes


def test_quest_tool_only_with_a_board_and_within_ceiling(tmp_path: Path) -> None:
    """The questboard tool is offered only once the repo uses a board (ADR-073)."""
    from cognoia.config import CognoiaConfig, save_config

    save_config(tmp_path, CognoiaConfig(questboard=True))
    tools = asyncio.run(create_mcp_server(tmp_path).list_tools())
    sizes = {t.name: len(json.dumps(t.to_mcp_tool().model_dump(exclude_none=True, exclude={"meta"})))
             for t in tools}
    assert len(sizes) == 9
    assert sizes["quest"] <= QUEST_TOOL_CEILING_CHARS, sizes["quest"]


def test_only_first_call_tools_load_upfront(tmp_path: Path) -> None:
    """Claude Code defers MCP tools behind ToolSearch (one extra ~30k-token turn per session).
    query_brain and inspect_context skip that; the rest stay deferred to keep the fixed cost low."""
    tools = asyncio.run(create_mcp_server(tmp_path).list_tools())
    upfront = {t.name for t in tools if (t.to_mcp_tool().meta or {}).get("anthropic/alwaysLoad")}
    assert upfront == {"query_brain", "inspect_context"}


def test_skill_fits_ceiling() -> None:
    assert len(SKILL.read_text(encoding="utf-8")) <= SKILL_CEILING_CHARS


def test_omitted_optional_strings_reach_service_as_none(tmp_path: Path, monkeypatch) -> None:
    """Tools expose `str = ""` (smaller schema) but the service still gets None."""
    from cognoia.agents import mcp_server

    seen: dict[str, dict] = {}
    monkeypatch.setattr(mcp_server.CognoiaToolService, "remember", lambda self, **kw: seen.setdefault("r", kw) and {})
    monkeypatch.setattr(mcp_server.CognoiaToolService, "memory_ops", lambda self, **kw: seen.setdefault("m", kw) and {})
    mcp = create_mcp_server(tmp_path)
    asyncio.run(mcp.call_tool("remember", {"kind": "decision", "title": "t", "what": "w"}))
    asyncio.run(mcp.call_tool("memory_ops", {"action": "topics"}))
    assert seen["r"]["what"] == "w"
    assert all(seen["r"][k] is None for k in ("why", "where", "learned", "topic_key", "supersedes_id"))
    assert all(v is None for k, v in seen["m"].items() if k != "action")
