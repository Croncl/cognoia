"""Unified SQLite storage manager for `structure.db` and `memory.db`.

`CognoiaDB` opens both databases and their schema; its methods live in mixins by topic:
`code_store` (files, nodes, edges, search), `memory_store`, `vector_store`, `telemetry_store`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Self

from cognoia.config import CognoiaConfig, load_config, memory_db_path, structure_db_path
from cognoia.storage.code_store import CodeGraphStore
from cognoia.storage.memory_store import MemoryStore
from cognoia.storage.records import (  # re-exported: callers import them from here
    CodeEdgeInput,
    CodeNodeInput,
    MemoryRecord,
    utc_now_iso,
)
from cognoia.storage.telemetry_store import TelemetryStore
from cognoia.storage.vector_store import VectorStore

__all__ = [
    "MEMORY_SCHEMA_VERSION",
    "STRUCTURE_SCHEMA_VERSION",
    "CodeEdgeInput",
    "CodeNodeInput",
    "CognoiaDB",
    "MemoryRecord",
    "utc_now_iso",
]

_STORAGE_DIR = Path(__file__).resolve().parent
_STRUCTURE_SQL = _STORAGE_DIR / "structure.sql"
_MEMORY_SQL = _STORAGE_DIR / "memory.sql"
STRUCTURE_SCHEMA_VERSION = 2
MEMORY_SCHEMA_VERSION = 2


class CognoiaDB(CodeGraphStore, MemoryStore, VectorStore, TelemetryStore):
    """Manages `structure.db` and `memory.db` with WAL, FTS5, optional sqlite-vec, and ATTACH."""

    def __init__(
        self,
        repo_root: Path,
        config: CognoiaConfig | None = None,
        enable_vec: bool | None = None,
    ) -> None:
        self.repo_root = repo_root
        self.config = config or load_config(repo_root)
        self.structure_path = structure_db_path(repo_root)
        self.memory_path = memory_db_path(repo_root)
        self._want_vec = self.config.vec_enabled if enable_vec is None else enable_vec
        self.vec_loaded = False

        self.structure_path.parent.mkdir(parents=True, exist_ok=True)
        self.struct_conn = self._open_conn(self.structure_path)
        self.mem_conn = self._open_conn(self.memory_path)
        self._attached = False

    def _open_conn(self, db_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        # The default 2 MB page cache is outgrown by the indexes of a large repo: every insert
        # rereads B-tree pages from the OS. 64 MB (allocated only as used) cut a 94k-node
        # index from 83 s to 72 s and its system time from 32 s to 5 s (ADR-068).
        conn.execute("PRAGMA cache_size = -65536;")

        if self._want_vec:
            try:
                import sqlite_vec  # type: ignore[import-not-found]

                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                conn.enable_load_extension(False)
                self.vec_loaded = True
            except (ImportError, OSError, sqlite3.Error):
                # Graceful fallback to FTS5-only when sqlite-vec is absent or blocked.
                self.vec_loaded = False
        return conn

    @staticmethod
    def _ensure_vec0_table(
        conn: sqlite3.Connection,
        table_name: str,
        ddl_sql: str,
        expected_dim: int,
    ) -> bool:
        """Create `vec0` virtual table or recreate it if `embedding_dim` changed (True)."""
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        recreated = row is not None and f"FLOAT[{expected_dim}]" not in (row["sql"] or "")
        if recreated:
            conn.execute(f"DROP TABLE IF EXISTS {table_name};")
        conn.execute(ddl_sql)
        return recreated

    def initialize(self) -> None:
        """Create/migrate schemas in both databases and attach memory.db to structure.db."""
        struct_ver = int(self.struct_conn.execute("PRAGMA user_version;").fetchone()[0])
        mem_ver = int(self.mem_conn.execute("PRAGMA user_version;").fetchone()[0])

        self.struct_conn.executescript(_STRUCTURE_SQL.read_text(encoding="utf-8"))
        self.mem_conn.executescript(_MEMORY_SQL.read_text(encoding="utf-8"))
        self._migrate_memory_schema()
        self.sync_fts_ids()
        self.sync_memory_search()

        if struct_ver < STRUCTURE_SCHEMA_VERSION:
            self.struct_conn.execute(f"PRAGMA user_version = {STRUCTURE_SCHEMA_VERSION};")
        if mem_ver < MEMORY_SCHEMA_VERSION:
            self.mem_conn.execute(f"PRAGMA user_version = {MEMORY_SCHEMA_VERSION};")

        if self.vec_loaded:
            dim = int(self.config.embedding_dim)
            if self._ensure_vec0_table(
                self.struct_conn,
                "vec_dense",
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_dense USING vec0(
                    entity_id TEXT,
                    entity_type TEXT,
                    embedding FLOAT[{dim}]
                );
                """,
                dim,
            ):
                self.struct_conn.execute("DELETE FROM vec_dense_ids")
            self.sync_dense_ids()
            self._ensure_vec0_table(
                self.mem_conn,
                "vec_memory_dense",
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS vec_memory_dense USING vec0(
                    memory_id TEXT,
                    embedding FLOAT[{dim}]
                );
                """,
                dim,
            )
        self.struct_conn.commit()
        self.mem_conn.commit()
        self.ensure_attached()

    def sync_memory_search(self) -> tuple[int, int]:
        """Bring the memory rows of `search_fts` (in this checkout's structure.db) in line with
        memory.db; returns (added, removed).

        memory.db changes under this checkout's feet: another worktree writes the same file
        (ADR-072) and a team pull replaces it. Both read the id map, which is indexed, so an
        open with nothing to do costs two small queries.
        """
        live = {
            r[0] for r in self.mem_conn.execute("SELECT id FROM memories WHERE status != 'superseded'")
        }
        indexed = {
            r[0]
            for r in self.struct_conn.execute(
                "SELECT entity_id FROM search_fts_ids WHERE entity_type = 'memory'"
            )
        }
        missing, extra = live - indexed, indexed - live
        if extra:
            self.fts_delete("memory", extra)
        for mid in missing:
            row = self.mem_conn.execute("SELECT title, body FROM memories WHERE id = ?", (mid,)).fetchone()
            if row is not None:
                self.fts_insert("memory", mid, row["title"], row["body"])
        if missing or extra:
            self.struct_conn.commit()
        return len(missing), len(extra)

    def _migrate_memory_schema(self) -> None:
        """Additive, idempotent migrations for `memory.db` created by older versions."""
        cols = {r["name"] for r in self.mem_conn.execute("PRAGMA table_info(memories)")}
        if "topic_key" not in cols:
            self.mem_conn.execute("ALTER TABLE memories ADD COLUMN topic_key TEXT")
        if "author" not in cols:  # who saved it (ADR-075)
            self.mem_conn.execute("ALTER TABLE memories ADD COLUMN author TEXT")
        link_cols = {r["name"] for r in self.mem_conn.execute("PRAGMA table_info(memory_links)")}
        if "cite" not in link_cols:  # hash of the lines an anchor cites (ADR-095)
            self.mem_conn.execute("ALTER TABLE memory_links ADD COLUMN cite TEXT")
        self.mem_conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_topic ON memories(topic_key, status)"
        )

    def ensure_attached(self) -> None:
        """Attach `memory.db` as `mem` on `struct_conn` for cross-database SQL queries."""
        if self._attached:
            return
        escaped = str(self.memory_path).replace("'", "''")
        self.struct_conn.execute(f"ATTACH DATABASE '{escaped}' AS mem;")
        self._attached = True

    def close(self) -> None:
        self.struct_conn.close()
        # memory.db is committed to Git, but WAL frames live in memory.db-wal (ignored).
        # SQLite only folds them back when the *last* connection closes, which rarely
        # happens with the MCP server and hooks running, so committed memories went stale.
        # A passive checkpoint after any write copies them into memory.db without blocking.
        if self.mem_conn.total_changes:
            try:
                self.mem_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except sqlite3.Error:
                pass  # best effort: a busy reader only delays it to the next write
        self.mem_conn.close()

    def __enter__(self) -> Self:
        self.initialize()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Index state & files
    # ------------------------------------------------------------------

    def stats(self, branch: str | None = None) -> dict[str, int]:
        if branch:
            files_count = self.struct_conn.execute(
                "SELECT COUNT(*) FROM files WHERE branch = ?", (branch,)
            ).fetchone()[0]
            nodes_count = self.struct_conn.execute(
                "SELECT COUNT(*) FROM code_nodes WHERE branch = ?", (branch,)
            ).fetchone()[0]
            edges_count = self.struct_conn.execute(
                """
                SELECT COUNT(*) FROM code_edges ce
                JOIN code_nodes cn ON cn.id = ce.src_id
                WHERE cn.branch = ?
                """,
                (branch,),
            ).fetchone()[0]
        else:
            files_count = self.struct_conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            nodes_count = self.struct_conn.execute("SELECT COUNT(*) FROM code_nodes").fetchone()[0]
            edges_count = self.struct_conn.execute("SELECT COUNT(*) FROM code_edges").fetchone()[0]

        mem_active = self.mem_conn.execute(
            "SELECT COUNT(*) FROM memories WHERE status = 'active'"
        ).fetchone()[0]
        mem_stale = self.mem_conn.execute(
            "SELECT COUNT(*) FROM memories WHERE status IN ('stale', 'needs_review')"
        ).fetchone()[0]
        return {
            "files": int(files_count),
            "nodes": int(nodes_count),
            "edges": int(edges_count),
            "memories_active": int(mem_active),
            "memories_stale": int(mem_stale),
        }

    # ------------------------------------------------------------------
    # Vector storage (sparse + sqlite-vec dense) & memory history
    # ------------------------------------------------------------------
