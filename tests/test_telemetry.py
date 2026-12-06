"""Tests for local token telemetry and estimated savings vs full-file baseline."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from cognoia.agents.claude_hooks import (
    handle_pre_tool_use,
    handle_prompt_submit,
    handle_session_start,
)
from cognoia.agents.mcp_server import CognoiaToolService
from cognoia.ast_engine.indexer import index_repository
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_viewer_payload

runner = CliRunner()


def test_token_telemetry_and_estimated_savings(tmp_path: Path) -> None:
    # Create a large module (~120 lines) where inspecting one short symbol saves reading the whole file
    filler = "\n".join(f"def helper_{i}(x: int) -> int:\n    return x + {i}\n" for i in range(45))
    target_fn = "def target_handler(user_id: str) -> str:\n    return user_id.strip()\n"
    (tmp_path / "big_module.py").write_text(filler + "\n" + target_fn, encoding="utf-8")

    index_repository(tmp_path, full=True, enable_vec=False)

    # 1. SessionStart resets state & logs session_start
    handle_session_start(tmp_path)

    # 2. PreToolUse Glob before graph lookup records guard_redirect
    guard = handle_pre_tool_use(tmp_path, "Glob", {"pattern": "**/*.py"})
    assert guard["decision"] == "deny"  # deny_once (default)

    # 3. UserPromptSubmit MISS records gated_skip with 0 delivered tokens
    miss = handle_prompt_submit(tmp_path, "nonexistent_symbol_xyz_123")
    assert miss["inject"] is False

    # 4. Inspecting target_handler delivers payload+slice << full file baseline
    svc = CognoiaToolService(tmp_path)
    ctx = svc.inspect_context("target_handler")
    assert ctx["found"] is True
    assert "telemetry" not in ctx  # Never leak telemetry into MCP payload

    svc.query_brain("target_handler")

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        tel = db.get_telemetry_summary()
        assert tel["events"] == 5
        assert tel["gated_skips"] >= 1
        assert tel["guard_redirects"] >= 1
        assert tel["baseline_tokens"] > tel["tokens_delivered"]
        assert tel["estimated_tokens_saved"] > 0
        assert tel["estimated_savings_pct"] > 0.0

    # CLI `cognoia stats --json` exposes telemetry cleanly
    cli_res = runner.invoke(app, ["stats", "--json", "--path", str(tmp_path)])
    assert cli_res.exit_code == 0, cli_res.output
    parsed = json.loads(cli_res.output)
    assert parsed["telemetry"]["estimated_tokens_saved"] > 0

    # Viewer payload includes telemetry summary
    viewer_data = build_viewer_payload(tmp_path)
    assert viewer_data["telemetry"]["events"] == 5
