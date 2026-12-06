"""Tests for SQL schema extraction, Markdown DOCUMENTS edges, and the local web viewer."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from typer.testing import CliRunner

from cognoia.ast_engine.indexer import index_repository
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_viewer_payload, export_graph_file, make_viewer_handler


def test_sql_references_queries_and_markdown_documents(tmp_path: Path) -> None:
    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE users (\n"
        "    id INTEGER PRIMARY KEY,\n"
        "    email TEXT NOT NULL\n"
        ");\n\n"
        "CREATE TABLE sessions (\n"
        "    id INTEGER PRIMARY KEY,\n"
        "    user_id INTEGER REFERENCES users(id)\n"
        ");\n",
        encoding="utf-8",
    )
    (tmp_path / "repo.py").write_text(
        "def load_sessions(conn):\n"
        "    return conn.execute('SELECT * FROM sessions').fetchall()\n",
        encoding="utf-8",
    )
    (tmp_path / "GUIDE.md").write_text(
        "# Session Loading\n"
        "Use `load_sessions` to query active sessions.\n",
        encoding="utf-8",
    )

    summary = index_repository(tmp_path, full=True, enable_vec=False)
    branch = summary.branch

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        edges = db.get_all_edges(branch)
        edge_set = {(e["src_id"], e["dst_id"], e["edge_type"]) for e in edges}

        assert (
            f"{branch}:schema.sql::sessions",
            f"{branch}:schema.sql::users",
            "REFERENCES",
        ) in edge_set
        assert (
            f"{branch}:repo.py::load_sessions",
            f"{branch}:schema.sql::sessions",
            "QUERIES",
        ) in edge_set
        assert (
            f"{branch}:GUIDE.md::sec_000",
            f"{branch}:repo.py::load_sessions",
            "DOCUMENTS",
        ) in edge_set


def test_viewer_payload_and_http_api(tmp_path: Path) -> None:
    (tmp_path / "mod.py").write_text("def ping():\n    return 'pong'\n", encoding="utf-8")
    summary = index_repository(tmp_path, full=True, enable_vec=False)

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        m1 = db.create_memory(
            kind="decision",
            title="Ping v1",
            body="Return pong string.",
            branch=summary.branch,
            targets=[{"target_id": f"{summary.branch}:mod.py::ping", "target_kind": "node", "relation": "ABOUT"}],
        )
        m2 = db.create_memory(
            kind="decision",
            title="Ping v2",
            body="Return pong literal string.",
            branch=summary.branch,
            targets=[{"target_id": f"{summary.branch}:mod.py::ping", "target_kind": "node", "relation": "ABOUT"}],
            supersedes_id=m1,
        )

    payload = build_viewer_payload(tmp_path)
    assert len(payload["nodes"]) >= 2
    assert len(payload["memories"]) == 2
    assert any(e["edge_type"] == "SUPERSEDES" for e in payload["memory_edges"])

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            html = resp.read().decode("utf-8")
            assert "Cognoia Viewer" in html

        with urlopen(f"http://127.0.0.1:{port}/api/graph") as resp:
            api_graph = json.loads(resp.read().decode("utf-8"))
            assert api_graph["branch"] == summary.branch

        with urlopen(f"http://127.0.0.1:{port}/api/graph.svg") as resp:
            svg_text = resp.read().decode("utf-8")
            assert "<svg" in svg_text and "ping" in svg_text

        with urlopen(f"http://127.0.0.1:{port}/api/history/{m2}") as resp:
            api_hist = json.loads(resp.read().decode("utf-8"))
            assert [v["id"] for v in api_hist["versions"]] == [m1, m2]
    finally:
        server.shutdown()
        server.server_close()

    # Static SVG & standalone HTML export via function and CLI
    svg_out = tmp_path / "graph.svg"
    html_out = tmp_path / "graph.html"
    runner = CliRunner()
    res_svg = runner.invoke(app, ["view", "--export", str(svg_out), "--path", str(tmp_path)])
    assert res_svg.exit_code == 0, res_svg.output
    assert svg_out.exists() and "<svg" in svg_out.read_text(encoding="utf-8")

    export_graph_file(tmp_path, html_out)
    html_content = html_out.read_text(encoding="utf-8")
    assert "Cognoia Viewer" in html_content and '"ping"' in html_content


def test_viewer_payload_is_limited_on_large_repos(tmp_path: Path) -> None:
    (tmp_path / "core.py").write_text(
        "def hub():\n    return 1\n\n" + "".join(f"def user_{i}():\n    return hub()\n\n" for i in range(8)),
        encoding="utf-8",
    )
    (tmp_path / "other.py").write_text("def lonely():\n    return 2\n", encoding="utf-8")
    summary = index_repository(tmp_path, full=True, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        mem = db.create_memory(
            kind="note",
            title="lonely matters",
            body="kept because a memory points at it",
            branch=summary.branch,
            targets=[{"target_id": f"{summary.branch}:other.py::lonely", "target_kind": "node", "relation": "ABOUT"}],
        )
    assert mem

    full = build_viewer_payload(tmp_path)
    assert full["truncated"] is None

    small = build_viewer_payload(tmp_path, max_symbols=2)
    syms = {n["name"] for n in small["nodes"] if n["kind"] != "file"}
    assert syms == {"lonely", "hub"}  # memory-anchored first, then most connected
    assert small["truncated"]["shown_symbols"] == 2 and small["truncated"]["total_symbols"] == 10
    ids = {n["id"] for n in small["nodes"]}
    assert all(e["src_id"] in ids and e["dst_id"] in ids for e in small["edges"])
    assert {n["file_path"] for n in small["nodes"] if n["kind"] == "file"} <= {"core.py", "other.py"}
