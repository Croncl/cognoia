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

TOOLS_CEILING_CHARS = 5499  # 7 tool schemas, measured 2026-12-09
SKILL_CEILING_CHARS = 5155  # SKILL.md, measured 2026-12-09

SKILL = Path(__file__).resolve().parents[1] / "src" / "cognoia" / "agents" / "SKILL.md"


def test_tool_schemas_fit_ceiling(tmp_path: Path) -> None:
    tools = asyncio.run(create_mcp_server(tmp_path).list_tools())
    sizes = {t.name: len(json.dumps(t.to_mcp_tool().model_dump(exclude_none=True))) for t in tools}
    assert len(sizes) == 7
    assert sum(sizes.values()) <= TOOLS_CEILING_CHARS, sizes


def test_skill_fits_ceiling() -> None:
    assert len(SKILL.read_text(encoding="utf-8")) <= SKILL_CEILING_CHARS
