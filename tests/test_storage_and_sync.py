"""Tests for dual SQLite storage, ATTACH cross-DB queries, versioning, and JSONL sync."""

from __future__ import annotations

from pathlib import Path

from syngraph.ast_engine.indexer import index_repository
from syngraph.config import SynGraphConfig
from syngraph.memory_engine.embeddings import EncodedBatch
from syngraph.storage.db import MEMORY_SCHEMA_VERSION, STRUCTURE_SCHEMA_VERSION, SynGraphDB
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


class _SimpleDimEmbedder:
    def __init__(self, dim: int) -> None:
        self.dim = dim

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        return EncodedBatch(
            dense=[[1.0] + [0.0] * (self.dim - 1) for _ in texts],
            sparse=[{"sym": 1.0} for _ in texts],
        )

    def encode_memories(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * (self.dim - 1) for _ in texts]

    def encode_query(self, query: str, *, include_dense: bool = True, include_sparse: bool = True):
        return ([1.0] + [0.0] * (self.dim - 1), {"sym": 1.0})

    def rerank_colbert(self, query: str, documents: list[str]) -> list[float]:
        return [0.5 for _ in documents]


def test_schema_version_dim_migration_and_memory_backfill(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")

    # Start in light mode (--no-vec) and store a memory without vector
    light_cfg = SynGraphConfig(mode="light", embedding_dim=8, use_vec=False)
    s1 = index_repository(tmp_path, full=True, enable_vec=False, cfg=light_cfg)
    with SynGraphDB(tmp_path, config=light_cfg, enable_vec=False) as db:
        struct_ver = db.struct_conn.execute("PRAGMA user_version;").fetchone()[0]
        mem_ver = db.mem_conn.execute("PRAGMA user_version;").fetchone()[0]
        assert struct_ver == STRUCTURE_SCHEMA_VERSION
        assert mem_ver == MEMORY_SCHEMA_VERSION
        mem_id = db.create_memory(
            kind="decision",
            title="Light mode memory",
            body="Recorded before enabling vectors.",
            branch=s1.branch,
            scope="global",
        )

    # Transition to vector mode (dim=8): backfill populates vec_memory_dense automatically
    vec_cfg_8 = SynGraphConfig(mode="standard", embedding_dim=8, use_vec=True)
    s2 = index_repository(
        tmp_path,
        full=True,
        enable_vec=True,
        cfg=vec_cfg_8,
        embedder=_SimpleDimEmbedder(8),
    )
    assert s2.memories_backfilled == 1
    with SynGraphDB(tmp_path, config=vec_cfg_8, enable_vec=True) as db:
        hits = db.search_memory_dense([1.0] + [0.0] * 7, limit=5)
        assert hits[0][0] == mem_id

    # Change embedding_dim (8 -> 4): vec_dense & vec_memory_dense recreate safely and backfill runs
    vec_cfg_4 = SynGraphConfig(mode="standard", embedding_dim=4, use_vec=True)
    s3 = index_repository(
        tmp_path,
        full=True,
        enable_vec=True,
        cfg=vec_cfg_4,
        embedder=_SimpleDimEmbedder(4),
    )
    assert s3.memories_backfilled == 1
    with SynGraphDB(tmp_path, config=vec_cfg_4, enable_vec=True) as db:
        assert db.get_memory(mem_id) is not None
        hits4 = db.search_memory_dense([1.0, 0.0, 0.0, 0.0], limit=5)
        assert hits4[0][0] == mem_id
