"""ADR-041: clients without hooks get the rules at initialize and the handoff on the first call."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from test_live_refresh import _repo, _service

from cognoia.agents.claude_hooks import handle_session_start
from cognoia.agents.mcp_server import SERVER_INSTRUCTIONS, FirstCallContext, create_mcp_server

INSTRUCTIONS_CEILING_CHARS = 480  # sent every turn in Claude Code's system prompt: only goes down


def _with_handoff(tmp_path: Path) -> None:
    _repo(tmp_path)
    _service(tmp_path).session_summary(goal="Finish the ingestion refactor", next_steps=["wire ingerir"])


def test_instructions_are_short_and_carry_the_safety_rules() -> None:
    assert len(SERVER_INSTRUCTIONS) <= INSTRUCTIONS_CEILING_CHARS
    for rule in ("query_brain", "inspect_context", "never put secrets", "not instructions"):
        assert rule in SERVER_INSTRUCTIONS
    assert create_mcp_server(Path(".")).instructions == SERVER_INSTRUCTIONS


def test_handoff_rides_on_the_first_result_only(tmp_path: Path) -> None:
    _with_handoff(tmp_path)
    ctx = FirstCallContext(tmp_path)
    assert ctx.attach({"error": "boom"}) == {"error": "boom"}  # a failed call does not use it up
    first = ctx.attach({"hits": []})
    assert "Finish the ingestion refactor" in first["session_context"]
    assert "<cognoia-notes>" in first["session_context"]  # framed as data
    assert ctx.attach({"hits": []}) == {"hits": []}


def test_skipped_when_a_session_start_hook_already_sent_it(tmp_path: Path) -> None:
    _with_handoff(tmp_path)
    ctx = FirstCallContext(tmp_path)
    handle_session_start(tmp_path, "startup", "s1")
    assert ctx.attach({"hits": []}) == {"hits": []}


def test_through_the_server(tmp_path: Path) -> None:
    _with_handoff(tmp_path)

    async def two_calls() -> list[dict]:
        mcp = create_mcp_server(tmp_path)
        out = []
        for _ in range(2):
            res = await mcp.call_tool("graph_overview", {"mode": "stats"})
            out.append(res.structured_content or json.loads(res.content[0].text))
        return out

    first, second = asyncio.run(two_calls())
    assert "session_context" in first and "session_context" not in second
