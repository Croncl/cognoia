"""Tests for graph diagnostics: circular deps, betweenness, fan-in/out, distances, and hotspots."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from typer.testing import CliRunner

from syngraph.agents.mcp_server import SynGraphToolService
from syngraph.ast_engine.graph_ops import analyze_graph_diagnostics
from syngraph.ast_engine.indexer import index_repository
from syngraph.cli import app
from syngraph.storage.db import SynGraphDB
from syngraph.viewer.server import make_viewer_handler

runner = CliRunner()


def test_graph_diagnostics_cycles_chokepoints_hotspots_and_cli(tmp_path: Path) -> None:
    # Circular imports between mod_a.py and mod_b.py
    (tmp_path / "mod_a.py").write_text(
        "import mod_b\n\ndef entry_a():\n    return bridge_step()\n",
        encoding="utf-8",
    )
    (tmp_path / "mod_b.py").write_text(
        "import mod_a\n\ndef bridge_step():\n    leaf_x()\n    return leaf_y()\n",
        encoding="utf-8",
    )
    (tmp_path / "mod_c.py").write_text(
        "def leaf_x():\n    return 1\n\ndef leaf_y():\n    return 2\n",
        encoding="utf-8",
    )

    summary = index_repository(tmp_path, full=True, enable_vec=False)
    branch = summary.branch
    bridge_id = f"{branch}:mod_b.py::bridge_step"

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        db.create_memory(
            kind="bugfix",
            title="Bridge race condition",
            body="Synchronize bridge_step before calling leaf_x.",
            branch=branch,
            scope="symbol",
            targets=[{"target_id": bridge_id, "target_kind": "node", "relation": "FIXED_IN"}],
        )
        diag = analyze_graph_diagnostics(db, branch, top_k=5)

    assert diag["summary"]["circular_dependencies"] >= 1
    assert any(c["kind"] == "import_cycle" for c in diag["circular_dependencies"])
    assert any(cp["name"] == "bridge_step" and cp["betweenness"] > 0 for cp in diag["chokepoints"])
    assert diag["coupling_hubs"]["high_fan_out"][0]["out_degree"] >= 2
    assert any(hs["node_id"] == bridge_id for hs in diag["risk_hotspots"])
    assert len(diag["suggestions"]) >= 2

    # MCP tool layer: graph_overview('diagnostics') + inspect_context centrality
    svc = SynGraphToolService(tmp_path)
    mcp_diag = svc.graph_overview("diagnostics")
    assert mcp_diag["mode"] == "diagnostics"
    assert mcp_diag["summary"]["circular_dependencies"] >= 1

    ctx = svc.inspect_context("bridge_step")
    assert ctx["centrality"]["betweenness"] > 0
    assert ctx["centrality"]["in_degree"] >= 1
    assert ctx["centrality"]["out_degree"] >= 2

    # CLI `syngraph doctor --json`
    cli_res = runner.invoke(app, ["doctor", "--json", "--path", str(tmp_path)])
    assert cli_res.exit_code == 0, cli_res.output
    parsed_cli = json.loads(cli_res.output)
    assert parsed_cli["summary"]["circular_dependencies"] >= 1

    # Viewer `/api/diagnostics`
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/diagnostics") as resp:
            api_diag = json.loads(resp.read().decode("utf-8"))
            assert api_diag["summary"]["circular_dependencies"] >= 1
    finally:
        server.shutdown()
        server.server_close()
