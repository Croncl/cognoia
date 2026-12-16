"""ADR-050: tables, text/vector indexes, AI models and libraries found in the code (Dados e IA tab)."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import pygit2

from cognoia.ast_engine.data_refs import DATA_REFS_VERSION, classify_model, scan_data_refs
from cognoia.ast_engine.data_view import build_data_view, data_summary, data_to_mermaid
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB

STORE = '''import sqlite3
import sqlite_vec


def open_db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vec_items USING vec0(embedding float[384])")
    return conn


def save_vector(conn, rowid, vec):
    conn.execute("INSERT INTO vec_items(rowid, embedding) VALUES (?, ?)", (rowid, vec))


def search_vectors(conn, vec):
    return conn.execute("SELECT rowid FROM vec_items WHERE embedding MATCH ? LIMIT 5", (vec,)).fetchall()


def add_user(conn, name):
    conn.execute("INSERT INTO users(name) VALUES (?)", (name,))


def list_users(conn):
    return conn.execute("SELECT u.name FROM users u JOIN teams t ON t.id = u.team").fetchall()


def remove_user(conn, name):
    conn.execute("DELETE FROM users WHERE name = ?", (name,))
'''

AI = '''from openai import OpenAI

from app.store import save_vector, search_vectors

EMBED_MODEL = "text-embedding-3-small"
CHAT_MODEL = "gpt-4o-mini"


def embed_text(client, text):
    return client.embeddings.create(model=EMBED_MODEL, input=text).data[0].embedding


def index_text(conn, client, rowid, text):
    save_vector(conn, rowid, embed_text(client, text))


def answer(conn, client, question):
    hits = search_vectors(conn, embed_text(client, question))
    return client.chat.completions.create(model=CHAT_MODEL, messages=[]), hits
'''

NOTES = '''"""Notes: select the user from the list, then update the team.

We delete from the cache when needed.
"""
from collections import OrderedDict


def pick(items):
    # select one from items
    return OrderedDict(items)
'''

SCHEMA = (
    "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, team INTEGER);\n"
    "CREATE TABLE teams (id INTEGER PRIMARY KEY);\n"
    "CREATE VIRTUAL TABLE docs_fts USING fts5(body);\n"
)

FILES = {"app/__init__.py": "", "app/store.py": STORE, "app/ai.py": AI, "app/notes.py": NOTES, "app/schema.sql": SCHEMA}


def _write_files(root: Path) -> None:
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _project(root: Path) -> str:
    _write_files(root)
    return index_repository(root, full=True, enable_vec=False).branch


def _refs(text: str, language: str = "python", kind: str = "code") -> set[tuple[str, str, str]]:
    return {(r.kind, r.name, r.op) for r in scan_data_refs(text, language=language, file_kind=kind)}


def test_scanner_reads_writes_and_creates() -> None:
    refs = scan_data_refs(STORE, language="python", file_kind="code")
    got = {(r.name, r.op, r.line) for r in refs if r.kind == "store"}
    assert ("vec_items", "create", 7) in got
    assert ("vec_items", "write", 12) in got and ("vec_items", "read", 16) in got
    assert ("users", "write", 20) in got and ("users", "write", 28) in got  # INSERT and DELETE
    assert ("users", "read", 24) in got and ("teams", "read", 24) in got  # FROM and JOIN
    assert ("users", "read", 28) not in got  # DELETE FROM is a write only
    vec = next(r for r in refs if r.op == "create")
    assert (vec.engine, vec.dim, vec.detail) == ("vec0", 384, "CREATE VIRTUAL TABLE vec_items USING vec0")
    assert {r.name for r in refs if r.kind == "library"} == {"SQLite", "sqlite-vec"}


def test_scanner_ignores_prose_imports_and_comments() -> None:
    assert _refs(NOTES) == set()
    assert _refs("from typing import Any\nimport os\n") == set()
    # Whole words only: `users_archive` is not `users`, `updated_at` is not an UPDATE.
    got = _refs('q = "SELECT updated_at FROM users_archive"\n')
    assert got == {("store", "users_archive", "read")}
    # Lower case SQL inside a string is still SQL.
    assert ("store", "orders", "write") in _refs('db.execute("update orders set paid = 1 where id = ?")\n')


def test_scanner_engines_dims_and_orm() -> None:
    pg = scan_data_refs(
        "CREATE TABLE items (id bigserial PRIMARY KEY, embedding vector(1536));\n", language="sql", file_kind="schema"
    )
    assert (pg[0].engine, pg[0].dim) == ("pgvector", 1536)
    fts = scan_data_refs("CREATE VIRTUAL TABLE notes_fts USING fts5(body);\n", language="sql", file_kind="schema")
    assert fts[0].engine == "fts5"
    view = scan_data_refs("CREATE VIEW active_users AS SELECT * FROM users;\n", language="sql", file_kind="schema")
    assert ("active_users", "create", "view") in {(r.name, r.op, r.engine) for r in view}
    orm = _refs("class User(Base):\n    __tablename__ = 'accounts'\n")
    assert ("store", "accounts", "create") in orm
    chroma = _refs("import chromadb\nc = client.get_or_create_collection(name='docs')\nc.add(ids=ids)\n")
    assert any(k == "store" and n == "docs" for k, n, _ in chroma)
    # Without the import, a `.get_collection("x")` call is not taken as Chroma.
    assert not any(k == "store" for k, _, _ in _refs("c = client.get_collection('docs')\n"))


def test_model_classification() -> None:
    assert classify_model("gpt-4o-mini") == ("chat", "OpenAI")
    assert classify_model("text-embedding-3-small") == ("embedding", "OpenAI")
    assert classify_model("BAAI/bge-reranker-v2-m3") == ("rerank", "BAAI")
    assert classify_model("nomic-embed-text")[0] == "embedding"
    assert classify_model("llama3.1:8b")[0] == "chat"
    for not_model in ("hello-world", "config.json", "https://x.y/z", "gpt-", "a/b/c/d"):
        assert classify_model(not_model) is None
    got = _refs(AI)
    assert ("model", "gpt-4o-mini", "use") in got and ("model", "text-embedding-3-small", "use") in got
    assert ("library", "OpenAI SDK", "import") in got
    js = _refs('import OpenAI from "openai";\nconst model = "claude-sonnet-4-5";\n', language="typescript")
    assert ("library", "OpenAI SDK", "import") in js and ("model", "claude-sonnet-4-5", "use") in js


def test_index_stores_refs_table_nodes_and_query_edges(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        node = db.struct_conn.execute(
            "SELECT kind, signature FROM code_nodes WHERE id = ?", (f"{branch}:app/store.py::vec_items",)
        ).fetchone()
        edges = {
            (r[0].split("::")[-1], r[1].split("::")[-1])
            for r in db.struct_conn.execute(
                "SELECT src_id, dst_id FROM code_edges WHERE edge_type = 'QUERIES' AND confidence = 'INFERRED'"
            )
        }
        rows = db.get_data_refs(branch)
        assert db.get_meta(f"data_refs:{branch}") == DATA_REFS_VERSION
    assert node is not None and node[0] == "table"  # a table created in code is a graph node
    assert {
        ("save_vector", "vec_items"),
        ("search_vectors", "vec_items"),
        ("add_user", "users"),
        ("remove_user", "users"),
        ("list_users", "users"),
        ("list_users", "teams"),
    } <= edges
    holders = {(r["symbol"], r["name"], r["op"]) for r in rows if r["kind"] == "store"}
    assert ("save_vector", "vec_items", "write") in holders and ("pick", "items", "read") not in holders


def test_backfill_fills_refs_of_unchanged_files(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.struct_conn.execute("DELETE FROM data_refs")
        db.set_meta(f"data_refs:{branch}", "0")
        db.struct_conn.commit()
    summary = index_repository(tmp_path, enable_vec=False)  # nothing changed on disk
    assert summary.files_indexed == 0
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert len(db.get_data_refs(branch)) > 10
        assert db.get_meta(f"data_refs:{branch}") == DATA_REFS_VERSION


def test_backfill_also_fills_files_resumed_after_a_crash(tmp_path: Path) -> None:
    """A new scanner, then a run killed after it began writing: the run that resumes skips the
    unchanged files, but they still need the new refs before the version is recorded."""
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.struct_conn.execute("DELETE FROM data_refs")
        db.set_meta(f"data_refs:{branch}", "0")
        db.clear_index_state(branch)  # what a crash leaves behind
        db.struct_conn.commit()
    summary = index_repository(tmp_path, enable_vec=False)
    assert summary.files_indexed == 0 and summary.files_skipped > 0
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert len(db.get_data_refs(branch)) > 10
        assert db.get_meta(f"data_refs:{branch}") == DATA_REFS_VERSION


def test_refresh_updates_refs_of_edited_files(tmp_path: Path) -> None:
    from cognoia.ast_engine.refresh import refresh_working_tree
    from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config

    cfg = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=False)
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, cfg)
    ensure_gitignore_entries(tmp_path)
    _write_files(tmp_path)
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "base", idx.write_tree(), [])
    index_repository(tmp_path, enable_vec=False, cfg=cfg)

    (tmp_path / "app/store.py").write_text(
        STORE + '\n\ndef audit(conn):\n    conn.execute("INSERT INTO audit_log(msg) VALUES (?)", ("x",))\n',
        encoding="utf-8",
    )
    with CognoiaDB(tmp_path, config=cfg, enable_vec=False) as db:
        refresh_working_tree(tmp_path, db, "main", cfg)
        rows = db.get_data_refs("main")
    assert ("audit", "audit_log", "write") in {(r["symbol"], r["name"], r["op"]) for r in rows}


def test_data_view_flows_summary_and_mermaid(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        view = build_data_view(db, branch, tmp_path)

    stores = {s["name"]: s for s in view["stores"]}
    assert stores["vec_items"]["category"] == "vector" and stores["vec_items"]["dim"] == 384
    assert stores["docs_fts"]["category"] == "text_index"
    assert stores["users"]["category"] == "relational" and not stores["users"]["external"]
    assert stores["users"]["defined_in"][0]["file"] == "app/schema.sql"
    assert {w["symbol"] for w in stores["users"]["writers"]} == {"add_user", "remove_user"}
    assert "items" not in stores  # prose in a comment
    assert {m["name"]: m["kind"] for m in view["models"]} == {"gpt-4o-mini": "chat", "text-embedding-3-small": "embedding"}
    assert {x["name"] for x in view["libraries"]} == {"SQLite", "sqlite-vec", "OpenAI SDK"}

    flows = {(f["store"], f["op"], tuple(v["symbol"] for v in f["via"])) for f in view["flows"]}
    assert ("vec_items", "write", ("index_text",)) in flows
    assert ("vec_items", "read", ("answer",)) in flows
    assert all("OpenAI SDK" in f["source"] for f in view["flows"])

    summary = data_summary(view)
    assert summary["vector_stores"] == ["vec_items (vec0, 384d) in app/store.py: written by 1, read by 1"]
    assert summary["totals"]["flows"] == len(view["flows"]) and "dynamic SQL" in summary["not_visible"]

    mermaid = data_to_mermaid(view)
    assert mermaid.startswith("flowchart LR\n") and mermaid.count("subgraph ") == 3
    assert "==>|write|" in mermaid and "-.->|read|" in mermaid and "vec0 · 384d" in mermaid
    assert "users" not in data_to_mermaid(view, tables=False)


def test_data_endpoint_export_cli_and_mcp(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from cognoia.agents.tool_service import CognoiaToolService
    from cognoia.cli import app
    from cognoia.viewer.server import export_graph_file, make_viewer_handler

    _project(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/data") as resp:
            plain = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/api/data?tests=1") as resp:
            tests = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
    assert not plain["include_tests"] and tests["include_tests"]
    assert plain["totals"]["vector"] == 1
    assert 'data-tab="data"' in page and "const EMBEDDED_DATAVIEW = /*__DATAVIEW__*/null" in page

    html = export_graph_file(tmp_path, tmp_path / "out" / "graph.html").read_text(encoding="utf-8")
    assert "/*__DATAVIEW__*/null" not in html and '"vec_items"' in html

    runner = CliRunner()
    text = runner.invoke(app, ["diagram", "--data", "--path", str(tmp_path)])
    assert text.exit_code == 0, text.output
    assert "Vector indexes:" in text.output and "vec_items (vec0, 384d)" in text.output
    assert "Not visible:" in text.output
    merm = runner.invoke(app, ["diagram", "--data", "--mermaid", "--path", str(tmp_path)])
    assert merm.output.startswith("flowchart LR")
    out = tmp_path / "data.md"
    assert runner.invoke(app, ["diagram", "--data", "-o", str(out), "--path", str(tmp_path)]).exit_code == 0
    assert "```mermaid\nflowchart LR" in out.read_text(encoding="utf-8")
    js = runner.invoke(app, ["diagram", "--data", "--json", "--path", str(tmp_path)])
    assert json.loads(js.output)["totals"]["models"] == 2

    res = CognoiaToolService(tmp_path).graph_overview(mode="data")
    assert res["mode"] == "data" and res["totals"]["models"] == 2 and res["flows"]
