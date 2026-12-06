"""Tests for dual SQLite storage, ATTACH cross-DB queries, versioning, and JSONL sync."""

from __future__ import annotations

from pathlib import Path

from syngraph.ast_engine.indexer import index_repository
from syngraph.storage.db import SynGraphDB
from syngraph.storage.sync_jsonl import export_memories, import_memories


def test_attach_cross_query_and_supersede(tmp_path: Path) -> None:
    src = tmp_path / "auth.py"
    src.write_text("def refresh_token(user_id: str) -> str:\n    return user_id\n", encoding="utf-8")

    summary = index_repository(tmp_path, full=True, enable_vec=False)
    assert summary.nodes_total >= 2

    target_id = f"{summary.branch}:auth.py::refresh_token"
    with SynGraphDB(tmp_path, enable_vec=False) as db:
        m1 = db.create_memory(
            kind="constraint",
            title="Validate tenant first",
            body="Do not issue token without checking tenant_id.",
            branch=summary.branch,
            scope="symbol",
            targets=[{"target_id": target_id, "target_kind": "node", "relation": "CONSTRAINS"}],
        )

        # Cross-DB ATTACH query joining mem.memories + mem.memory_links + code_nodes
        rows = db.get_memories_for_target(target_id)
        assert len(rows) == 1
        assert rows[0]["id"] == m1
        assert rows[0]["symbol_name"] == "refresh_token"

        # Supersede preserves v1 and activates v2
        m2 = db.create_memory(
            kind="constraint",
            title="Validate tenant and role",
            body="Check both tenant_id and active role before issuing token.",
            branch=summary.branch,
            scope="symbol",
            targets=[{"target_id": target_id, "target_kind": "node", "relation": "CONSTRAINS"}],
            supersedes_id=m1,
        )
        old = db.get_memory(m1)
        new = db.get_memory(m2)
        assert old is not None and old.status == "superseded"
        assert new is not None and new.status == "active" and new.version == 2

        active_rows = db.get_memories_for_target(target_id, statuses=["active"])
        assert [r["id"] for r in active_rows] == [m2]

        # FTS5 search finds v2 and excludes superseded v1
        fts_hits = db.search_fts("tenant", entity_type="memory")
        hit_ids = [r["entity_id"] for r in fts_hits]
        assert m2 in hit_ids
        assert m1 not in hit_ids


def test_jsonl_export_and_idempotent_import(tmp_path: Path) -> None:
    jsonl_path = tmp_path / ".syngraph" / "memories.jsonl"
    with SynGraphDB(tmp_path, enable_vec=False) as db:
        m1 = db.create_memory(
            kind="decision",
            title="Use WAL mode",
            body="Enable SQLite WAL for concurrent reads.",
            branch="main",
            scope="global",
        )
        m2 = db.create_memory(
            kind="decision",
            title="Use WAL + busy_timeout",
            body="Enable WAL and 5s busy_timeout.",
            branch="main",
            scope="global",
            supersedes_id=m1,
        )
        exported = export_memories(db, jsonl_path)
        assert exported == 2

    # Recreate memory.db cleanly and import
    (tmp_path / ".syngraph" / "memory.db").unlink()
    with SynGraphDB(tmp_path, enable_vec=False) as db2:
        imported, skipped = import_memories(db2, jsonl_path)
        assert imported == 2
        assert skipped == 0

        # Second import is idempotent
        imported2, skipped2 = import_memories(db2, jsonl_path)
        assert imported2 == 0
        assert skipped2 == 2

        rec1 = db2.get_memory(m1)
        rec2 = db2.get_memory(m2)
        assert rec1 is not None and rec1.status == "superseded"
        assert rec2 is not None and rec2.supersedes_id == m1 and rec2.version == 2
