"""Tests for the 6 consolidated MCP tools, hook token budgets, hook-guard, and agent setup."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from cognoia.agents.claude_hooks import (
    dispatch_hook_stdin,
    handle_pre_tool_use,
    handle_prompt_submit,
    handle_session_start,
)
from cognoia.agents.mcp_server import create_mcp_server
from cognoia.agents.setup import SUPPORTED_AGENTS, setup_agent
from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def test_mcp_six_tools_and_token_budgets(tmp_path: Path) -> None:
    (tmp_path / "core.py").write_text(
        "def helper():\n    return 42\n\n"
        "def process_order(order_id: str) -> int:\n    return helper()\n",
        encoding="utf-8",
    )
    summary = index_repository(tmp_path, full=True, enable_vec=False)
    target_id = f"{summary.branch}:core.py::process_order"

    # Global memory + symbol-scoped memory
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.create_memory(
            kind="constraint",
            title="Idempotent orders",
            body="Always validate idempotency key on order processing.",
            branch=summary.branch,
            scope="global",
        )

    # Verify FastMCP registers all 8 consolidated tools with valid JSON schemas
    mcp = create_mcp_server(tmp_path)
    assert mcp.name == "cognoia"
    tools = asyncio.run(mcp.list_tools())
    tool_names = {t.name for t in tools}
    assert tool_names == {
        "inspect_context",
        "query_brain",
        "trace_path",
        "graph_overview",
        "remember",
        "memory_ops",
        "sources",
        "session_summary",
    }
    for tool in tools:
        assert isinstance(tool.parameters, dict)
        assert tool.parameters.get("type") == "object"

    svc = CognoiaToolService(tmp_path)
    rem = svc.remember(
        kind="gotcha",
        title="Helper returns int",
        body="process_order expects integer response from helper.",
        targets=[target_id],
        scope="symbol",
    )
    mem_id = rem["memory_id"]

    ctx = svc.inspect_context("process_order", depth=1)
    assert ctx["found"] is True
    assert ctx["target"]["id"].endswith("::process_order")
    assert len(ctx["memories"]) == 1
    assert any(" helper " in n for group in ctx["neighbors"].values() for n in group)

    q = svc.query_brain("process_order")
    assert q["confidence"] == "STRONG"
    assert q["hits"][0]["id"].endswith("::process_order")

    traced = svc.trace_path("process_order", "helper")
    assert traced["found"] is True
    assert traced["confidence"] == "EXTRACTED"

    overview_stats = svc.graph_overview("stats")
    assert overview_stats["nodes"] >= 3
    overview_clusters = svc.graph_overview("clusters")
    assert len(overview_clusters["clusters"]) >= 1

    # Supersede and inspect history
    rem2 = svc.remember(
        kind="gotcha",
        title="Helper returns positive int",
        body="process_order expects positive integer from helper.",
        targets=[target_id],
        scope="symbol",
        supersedes_id=mem_id,
    )
    hist = svc.memory_ops("history", rem2["memory_id"])
    assert len(hist["versions"]) == 2
    assert hist["versions"][0]["status"] == "superseded"
    assert hist["versions"][1]["status"] == "active"

    # Hook budgets
    ss = handle_session_start(tmp_path)
    assert ss["tokens"] <= 200
    assert "Cognoia" in ss["text"]

    # After SessionStart (graph_queried=False), the first broad Glob is refused once with instructions
    guard_glob = handle_pre_tool_use(tmp_path, "Glob", {"pattern": "**/*.py"})
    assert guard_glob["decision"] == "advise"

    # Targeted Read with offset/limit is never blocked
    guard_read_slice = handle_pre_tool_use(
        tmp_path, "Read", {"file_path": "core.py", "offset": 1, "limit": 20}
    )
    assert guard_read_slice["decision"] == "allow"

    # Once query_brain runs, graph_queried=True allows Glob
    svc.query_brain("process_order")
    guard_glob_after = handle_pre_tool_use(tmp_path, "Glob", {"pattern": "**/*.py"})
    assert guard_glob_after["decision"] == "allow"

    # UserPromptSubmit gating: MISS -> zero tokens, STRONG -> <= 300 tokens
    miss_prompt = handle_prompt_submit(tmp_path, "completely_unrelated_xyz_999")
    assert miss_prompt["inject"] is False
    assert miss_prompt["tokens"] == 0

    strong_prompt = handle_prompt_submit(tmp_path, "process_order")
    assert strong_prompt["inject"] is True
    assert strong_prompt["tokens"] <= 300

    stdin_out = json.loads(dispatch_hook_stdin(tmp_path, "session-start", "{}"))
    assert stdin_out["systemMessage"].startswith("🧠 Cognoia ativo")
    assert "additionalContext" in stdin_out["hookSpecificOutput"]


def test_setup_all_five_agents(tmp_path: Path) -> None:
    for agent in SUPPORTED_AGENTS:
        agent_dir = tmp_path / agent
        agent_dir.mkdir()
        written = setup_agent(agent_dir, agent)
        # Cline's MCP entry goes to its global file, written only once Cline has run
        assert len(written) >= (1 if agent == "cline" else 2)
        for path in written:
            assert path.exists()
