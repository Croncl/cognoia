"""Unified SQLite storage manager for `structure.db` and `memory.db`."""

from __future__ import annotations

import json
import re
import sqlite3
import struct
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from ulid import ULID

from cognoia.config import CognoiaConfig, load_config, memory_db_path, structure_db_path

_STORAGE_DIR = Path(__file__).resolve().parent
_STRUCTURE_SQL = _STORAGE_DIR / "structure.sql"
_MEMORY_SQL = _STORAGE_DIR / "memory.sql"
STRUCTURE_SCHEMA_VERSION = 2
MEMORY_SCHEMA_VERSION = 2


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_fts_query(query: str) -> str:
    """Convert arbitrary user query into a safe FTS5 MATCH expression."""
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    if not tokens:
        return ""
    if len(tokens) == 1:
        return f'"{tokens[0]}"*'
    return " OR ".join(f'"{tok}"*' for tok in tokens)


@dataclass
class CodeNodeInput:
    id: str
    branch: str
    kind: str
    name: str
    signature: str | None
    start_line: int
    end_line: int
    signature_hash: str
    body_hash: str
    content_for_fts: str = ""


@dataclass
class CodeEdgeInput:
    src_id: str
    dst_id: str
    edge_type: str
    confidence: str = "EXTRACTED"
    source: str = "ast"


@dataclass
class MemoryRecord:
    id: str
    kind: str
    scope: str
    title: str
    body: str
    status: str
    version: int
    supersedes_id: str | None
    branch: str
    commit_sha: str | None
    created_at: str
    revalidated_at: str | None
    links: list[dict[str, str]]
    topic_key: str | None = None


class CognoiaDB:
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
    ) -> None:
        """Create `vec0` virtual table or recreate it if `embedding_dim` changed."""
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        if row is not None and f"FLOAT[{expected_dim}]" not in (row["sql"] or ""):
            conn.execute(f"DROP TABLE IF EXISTS {table_name};")
        conn.execute(ddl_sql)

    def initialize(self) -> None:
        """Create/migrate schemas in both databases and attach memory.db to structure.db."""
        struct_ver = int(self.struct_conn.execute("PRAGMA user_version;").fetchone()[0])
        mem_ver = int(self.mem_conn.execute("PRAGMA user_version;").fetchone()[0])

        self.struct_conn.executescript(_STRUCTURE_SQL.read_text(encoding="utf-8"))
        self.mem_conn.executescript(_MEMORY_SQL.read_text(encoding="utf-8"))
        self._migrate_memory_schema()

        if struct_ver < STRUCTURE_SCHEMA_VERSION:
            self.struct_conn.execute(f"PRAGMA user_version = {STRUCTURE_SCHEMA_VERSION};")
        if mem_ver < MEMORY_SCHEMA_VERSION:
            self.mem_conn.execute(f"PRAGMA user_version = {MEMORY_SCHEMA_VERSION};")

        if self.vec_loaded:
            dim = int(self.config.embedding_dim)
            self._ensure_vec0_table(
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
            )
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

    def _migrate_memory_schema(self) -> None:
        """Additive, idempotent migrations for `memory.db` created by older versions."""
        cols = {r["name"] for r in self.mem_conn.execute("PRAGMA table_info(memories)")}
        if "topic_key" not in cols:
            self.mem_conn.execute("ALTER TABLE memories ADD COLUMN topic_key TEXT")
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
    def get_meta(self, key: str) -> str | None:
        row = self.struct_conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.struct_conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.struct_conn.commit()

    def get_index_state(self, branch: str) -> sqlite3.Row | None:
        return self.struct_conn.execute(
            "SELECT branch, last_commit_sha, updated_at FROM index_state WHERE branch = ?",
            (branch,),
        ).fetchone()

    def clear_index_state(self, branch: str) -> None:
        """Mark `branch` as not fully indexed (committed with the next structure commit)."""
        self.struct_conn.execute("DELETE FROM index_state WHERE branch = ?", (branch,))

    def set_index_state(self, branch: str, commit_sha: str) -> None:
        self.struct_conn.execute(
            """
            INSERT INTO index_state(branch, last_commit_sha, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(branch) DO UPDATE SET
                last_commit_sha = excluded.last_commit_sha,
                updated_at = excluded.updated_at
            """,
            (branch, commit_sha, utc_now_iso()),
        )
        self.struct_conn.commit()

    def get_files_map(self, branch: str) -> dict[str, sqlite3.Row]:
        rows = self.struct_conn.execute(
            "SELECT id, path, file_hash, kind, language FROM files WHERE branch = ?",
            (branch,),
        ).fetchall()
        return {row["path"]: row for row in rows}

    def upsert_file(
        self,
        branch: str,
        path: str,
        file_hash: str,
        kind: str,
        language: str | None,
    ) -> int:
        now = utc_now_iso()
        self.struct_conn.execute(
            """
            INSERT INTO files(branch, path, file_hash, kind, language, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(branch, path) DO UPDATE SET
                file_hash = excluded.file_hash,
                kind = excluded.kind,
                language = excluded.language,
                updated_at = excluded.updated_at
            """,
            (branch, path, file_hash, kind, language, now),
        )
        row = self.struct_conn.execute(
            "SELECT id FROM files WHERE branch = ? AND path = ?",
            (branch, path),
        ).fetchone()
        assert row is not None
        return int(row["id"])

    def delete_file(self, branch: str, path: str) -> list[str]:
        """Delete a file and its cascading nodes/FTS entries, returning deleted node IDs."""
        row = self.struct_conn.execute(
            "SELECT id FROM files WHERE branch = ? AND path = ?",
            (branch, path),
        ).fetchone()
        if row is None:
            return []
        file_id = int(row["id"])
        node_rows = self.struct_conn.execute(
            "SELECT id FROM code_nodes WHERE file_id = ?",
            (file_id,),
        ).fetchall()
        node_ids = [r["id"] for r in node_rows]
        if node_ids:
            placeholders = ",".join("?" for _ in node_ids)
            self.struct_conn.execute(
                f"DELETE FROM search_fts WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                node_ids,
            )
            self.struct_conn.execute(
                f"DELETE FROM vec_sparse WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                node_ids,
            )
            if self.vec_loaded:
                self.struct_conn.execute(
                    f"DELETE FROM vec_dense WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                    node_ids,
                )
        self.struct_conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
        self.struct_conn.commit()
        return node_ids

    # ------------------------------------------------------------------
    # Code nodes & edges
    # ------------------------------------------------------------------
    def get_nodes_for_file(self, file_id: int) -> dict[str, sqlite3.Row]:
        rows = self.struct_conn.execute(
            "SELECT * FROM code_nodes WHERE file_id = ?",
            (file_id,),
        ).fetchall()
        return {row["id"]: row for row in rows}

    def replace_file_nodes(self, file_id: int, nodes: list[CodeNodeInput]) -> None:
        """Replace all `code_nodes` and their `search_fts` entries for a given `file_id`."""
        old_rows = self.struct_conn.execute(
            "SELECT id FROM code_nodes WHERE file_id = ?",
            (file_id,),
        ).fetchall()
        old_ids = {r["id"] for r in old_rows}
        new_ids = {n.id for n in nodes}
        removed_ids = sorted(old_ids - new_ids)

        if old_ids:
            old_list = sorted(old_ids)
            placeholders = ",".join("?" for _ in old_list)
            self.struct_conn.execute(
                f"DELETE FROM search_fts WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                old_list,
            )
            # Always refresh outgoing edges from this file; only drop incoming edges to removed symbols.
            self.struct_conn.execute(
                f"DELETE FROM code_edges WHERE src_id IN ({placeholders})",
                old_list,
            )
            if removed_ids:
                rem_placeholders = ",".join("?" for _ in removed_ids)
                self.struct_conn.execute(
                    f"DELETE FROM code_edges WHERE dst_id IN ({rem_placeholders})",
                    removed_ids,
                )

        # Temporarily disable FK cascade delete for surviving node IDs' incoming edges
        if old_ids:
            surviving_edges = self.struct_conn.execute(
                f"""
                SELECT src_id, dst_id, edge_type, confidence, source
                FROM code_edges
                WHERE dst_id IN ({",".join("?" for _ in old_ids)})
                """,
                sorted(old_ids),
            ).fetchall()
        else:
            surviving_edges = []

        self.struct_conn.execute("DELETE FROM code_nodes WHERE file_id = ?", (file_id,))

        for node in nodes:
            self.struct_conn.execute(
                """
                INSERT INTO code_nodes(
                    id, branch, file_id, kind, name, signature,
                    start_line, end_line, signature_hash, body_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    node.id,
                    node.branch,
                    file_id,
                    node.kind,
                    node.name,
                    node.signature,
                    node.start_line,
                    node.end_line,
                    node.signature_hash,
                    node.body_hash,
                ),
            )
            fts_content = node.content_for_fts or (node.signature or node.name)
            self.struct_conn.execute(
                """
                INSERT INTO search_fts(entity_type, entity_id, title, content)
                VALUES ('code', ?, ?, ?)
                """,
                (node.id, node.name, fts_content),
            )

        for edge in surviving_edges:
            if edge["dst_id"] in new_ids:
                self.struct_conn.execute(
                    """
                    INSERT OR IGNORE INTO code_edges(src_id, dst_id, edge_type, confidence, source)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (edge["src_id"], edge["dst_id"], edge["edge_type"], edge["confidence"], edge["source"]),
                )

    def upsert_edges(self, edges: list[CodeEdgeInput]) -> int:
        """Insert edges whose endpoints both exist in `code_nodes`."""
        if not edges:
            return 0
        existing = {
            r["id"]
            for r in self.struct_conn.execute("SELECT id FROM code_nodes").fetchall()
        }
        inserted = 0
        for edge in edges:
            if edge.src_id in existing and edge.dst_id in existing:
                self.struct_conn.execute(
                    """
                    INSERT OR REPLACE INTO code_edges(src_id, dst_id, edge_type, confidence, source)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (edge.src_id, edge.dst_id, edge.edge_type, edge.confidence, edge.source),
                )
                inserted += 1
        return inserted

    def commit_structure(self) -> None:
        self.struct_conn.commit()

    def list_indexed_branches(self) -> list[str]:
        rows = self.struct_conn.execute(
            "SELECT branch FROM index_state UNION SELECT DISTINCT branch FROM files ORDER BY 1"
        ).fetchall()
        return [r[0] for r in rows]

    def clear_branch_structure(self, branch: str) -> None:
        """Remove all structural rows for a branch before a `--full` reindex."""
        node_ids = [
            r["id"]
            for r in self.struct_conn.execute(
                "SELECT id FROM code_nodes WHERE branch = ?", (branch,)
            ).fetchall()
        ]
        tables = ["search_fts", "vec_sparse"] + (["vec_dense"] if self.vec_loaded else [])
        # Chunked: a large repo has far more nodes than SQLite's bound-variable limit (32766).
        for i in range(0, len(node_ids), 500):
            chunk = node_ids[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            for table in tables:
                self.struct_conn.execute(
                    f"DELETE FROM {table} WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                    chunk,
                )
        self.struct_conn.execute("DELETE FROM files WHERE branch = ?", (branch,))
        self.struct_conn.execute("DELETE FROM index_state WHERE branch = ?", (branch,))
        self.struct_conn.commit()

    def find_nodes_by_name(self, name: str, branch: str | None = None) -> list[sqlite3.Row]:
        if branch:
            return self.struct_conn.execute(
                """
                SELECT cn.*, f.path AS file_path
                FROM code_nodes cn
                JOIN files f ON f.id = cn.file_id
                WHERE cn.name = ? AND cn.branch = ?
                """,
                (name, branch),
            ).fetchall()
        return self.struct_conn.execute(
            """
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.name = ?
            """,
            (name,),
        ).fetchall()

    def node_content(self, node_id: str) -> str:
        """Full indexed text of one node (a document chunk is stored whole, ADR-044)."""
        row = self.struct_conn.execute(
            "SELECT content FROM search_fts WHERE entity_type = 'code' AND entity_id = ? LIMIT 1",
            (node_id,),
        ).fetchone()
        return str(row[0]) if row else ""

    def search_text(self, entity_type: str, entity_id: str, max_chars: int = 3000) -> str:
        """Indexed title + content of one entity (beginning only), for relevance checks."""
        row = self.struct_conn.execute(
            "SELECT title, content FROM search_fts WHERE entity_type = ? AND entity_id = ? LIMIT 1",
            (entity_type, entity_id),
        ).fetchone()
        return f"{row[0]} {row[1]}"[:max_chars] if row else ""

    def node_ids_of_kinds(self, node_ids: list[str], kinds: tuple[str, ...]) -> set[str]:
        """Subset of `node_ids` whose node kind is in `kinds`."""
        found: set[str] = set()
        kind_marks = ",".join("?" for _ in kinds)
        for i in range(0, len(node_ids), 500):
            chunk = node_ids[i : i + 500]
            marks = ",".join("?" for _ in chunk)
            found.update(
                r[0]
                for r in self.struct_conn.execute(
                    f"SELECT id FROM code_nodes WHERE id IN ({marks}) AND kind IN ({kind_marks})",
                    [*chunk, *kinds],
                )
            )
        return found

    def get_node(self, node_id: str) -> sqlite3.Row | None:
        return self.struct_conn.execute(
            """
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.id = ?
            """,
            (node_id,),
        ).fetchone()

    def get_all_nodes(self, branch: str) -> list[sqlite3.Row]:
        return self.struct_conn.execute(
            """
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.branch = ?
            """,
            (branch,),
        ).fetchall()

    def get_all_edges(self, branch: str) -> list[sqlite3.Row]:
        return self.struct_conn.execute(
            """
            SELECT ce.*
            FROM code_edges ce
            JOIN code_nodes src ON src.id = ce.src_id
            WHERE src.branch = ?
            """,
            (branch,),
        ).fetchall()

    # ------------------------------------------------------------------
    # Search FTS5
    # ------------------------------------------------------------------
    def search_fts(
        self,
        query: str,
        entity_type: str | None = None,
        limit: int = 10,
    ) -> list[sqlite3.Row]:
        fts_expr = _sanitize_fts_query(query)
        if not fts_expr:
            return []
        if entity_type:
            return self.struct_conn.execute(
                """
                SELECT entity_type, entity_id, title, content, bm25(search_fts) AS rank
                FROM search_fts
                WHERE search_fts MATCH ? AND entity_type = ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_expr, entity_type, limit),
            ).fetchall()
        return self.struct_conn.execute(
            """
            SELECT entity_type, entity_id, title, content, bm25(search_fts) AS rank
            FROM search_fts
            WHERE search_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (fts_expr, limit),
        ).fetchall()

    # ------------------------------------------------------------------
    # Memories & cross-DB queries (ATTACH)
    # ------------------------------------------------------------------
    def create_memory(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        branch: str,
        commit_sha: str | None = None,
        scope: str = "symbol",
        targets: list[dict[str, str]] | None = None,
        supersedes_id: str | None = None,
        memory_id: str | None = None,
        status: str = "active",
        version: int | None = None,
        created_at: str | None = None,
        topic_key: str | None = None,
    ) -> str:
        """Insert a versioned episodic memory and anchor links.

        When `topic_key` is given without an explicit `supersedes_id`, the newest live
        memory of that topic is superseded automatically: the topic groups, the
        `supersedes_id` chain versions inside the group.
        """
        mem_id = memory_id or str(ULID())
        ts = created_at or utc_now_iso()
        ver = version if version is not None else 1
        if topic_key and not supersedes_id and status != "superseded" and memory_id is None:
            current = self.get_topic_head(topic_key)
            if current is not None:
                supersedes_id = current.id

        if supersedes_id:
            prev = self.mem_conn.execute(
                "SELECT version FROM memories WHERE id = ?",
                (supersedes_id,),
            ).fetchone()
            if prev is not None:
                if version is None:
                    ver = int(prev["version"]) + 1
                self.mem_conn.execute(
                    "UPDATE memories SET status = 'superseded' WHERE id = ?",
                    (supersedes_id,),
                )
                self.struct_conn.execute(
                    "DELETE FROM search_fts WHERE entity_type = 'memory' AND entity_id = ?",
                    (supersedes_id,),
                )

        self.mem_conn.execute(
            """
            INSERT INTO memories(
                id, kind, scope, title, body, status, version,
                supersedes_id, branch, commit_sha, created_at, revalidated_at, topic_key
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                mem_id, kind, scope, title, body, status, ver,
                supersedes_id, branch, commit_sha, ts, topic_key,
            ),
        )

        for link in targets or []:
            self.mem_conn.execute(
                """
                INSERT OR IGNORE INTO memory_links(memory_id, target_id, target_kind, relation)
                VALUES (?, ?, ?, ?)
                """,
                (
                    mem_id,
                    link["target_id"],
                    link.get("target_kind", "node"),
                    link.get("relation", "ABOUT"),
                ),
            )

        self.mem_conn.commit()

        if status != "superseded":
            self.struct_conn.execute(
                "DELETE FROM search_fts WHERE entity_type = 'memory' AND entity_id = ?",
                (mem_id,),
            )
            self.struct_conn.execute(
                """
                INSERT INTO search_fts(entity_type, entity_id, title, content)
                VALUES ('memory', ?, ?, ?)
                """,
                (mem_id, title, body),
            )
            self.struct_conn.commit()
        return mem_id

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        row = self.mem_conn.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if row is None:
            return None
        links = self._get_links_for_memory(memory_id)
        return self._row_to_memory(row, links)

    def _get_links_for_memory(self, memory_id: str) -> list[dict[str, str]]:
        rows = self.mem_conn.execute(
            "SELECT target_id, target_kind, relation FROM memory_links WHERE memory_id = ? ORDER BY target_id, relation",
            (memory_id,),
        ).fetchall()
        return [
            {
                "target_id": r["target_id"],
                "target_kind": r["target_kind"],
                "relation": r["relation"],
            }
            for r in rows
        ]

    @staticmethod
    def _row_to_memory(row: sqlite3.Row, links: list[dict[str, str]]) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            kind=row["kind"],
            scope=row["scope"],
            title=row["title"],
            body=row["body"],
            status=row["status"],
            version=int(row["version"]),
            supersedes_id=row["supersedes_id"],
            branch=row["branch"],
            commit_sha=row["commit_sha"],
            created_at=row["created_at"],
            revalidated_at=row["revalidated_at"],
            links=links,
            topic_key=row["topic_key"] if "topic_key" in row.keys() else None,  # noqa: SIM118 (sqlite3.Row)
        )

    def get_topic_head(self, topic_key: str) -> MemoryRecord | None:
        """Newest non-superseded memory for `topic_key`."""
        row = self.mem_conn.execute(
            """
            SELECT * FROM memories
            WHERE topic_key = ? AND status != 'superseded'
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (topic_key,),
        ).fetchone()
        return self._row_to_memory(row, self._get_links_for_memory(row["id"])) if row else None

    def list_topics(self) -> list[dict[str, Any]]:
        """Distinct topic keys with live/total counts and the newest title."""
        rows = self.mem_conn.execute(
            """
            SELECT topic_key,
                   COUNT(*) AS total,
                   SUM(status != 'superseded') AS live,
                   MAX(created_at) AS last_at
            FROM memories WHERE topic_key IS NOT NULL
            GROUP BY topic_key ORDER BY topic_key
            """
        ).fetchall()
        out = []
        for r in rows:
            head = self.get_topic_head(r["topic_key"])
            out.append(
                {
                    "topic_key": r["topic_key"],
                    "total": int(r["total"]),
                    "live": int(r["live"] or 0),
                    "last_at": r["last_at"],
                    "title": head.title if head else None,
                }
            )
        return out

    def list_memories(
        self,
        *,
        statuses: list[str] | None = None,
        branch: str | None = None,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        if branch:
            clauses.append("branch = ?")
            params.append(branch)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.mem_conn.execute(
            f"SELECT * FROM memories {where} ORDER BY id ASC",
            params,
        ).fetchall()
        return [self._row_to_memory(r, self._get_links_for_memory(r["id"])) for r in rows]

    def get_memories_for_target(
        self,
        target_id: str,
        statuses: list[str] | None = None,
    ) -> list[sqlite3.Row]:
        """Cross-database query using ATTACH (`mem.memories` joined with `code_nodes`)."""
        self.ensure_attached()
        statuses = statuses or ["active", "stale", "needs_review"]
        placeholders = ",".join("?" for _ in statuses)
        return self.struct_conn.execute(
            f"""
            SELECT m.*, ml.relation, ml.target_kind, cn.name AS symbol_name, cn.signature
            FROM mem.memories m
            JOIN mem.memory_links ml ON ml.memory_id = m.id
            LEFT JOIN code_nodes cn ON cn.id = ml.target_id
            WHERE ml.target_id = ?
              AND m.status IN ({placeholders})
            ORDER BY m.created_at DESC
            """,
            [target_id, *statuses],
        ).fetchall()

    def update_memory_status(
        self,
        memory_id: str,
        status: str,
        revalidated_at: str | None = None,
    ) -> None:
        self.mem_conn.execute(
            """
            UPDATE memories
            SET status = ?, revalidated_at = COALESCE(?, revalidated_at)
            WHERE id = ?
            """,
            (status, revalidated_at, memory_id),
        )
        self.mem_conn.commit()
        if status == "superseded":
            self.struct_conn.execute(
                "DELETE FROM search_fts WHERE entity_type = 'memory' AND entity_id = ?",
                (memory_id,),
            )
            self.struct_conn.commit()

    def set_memory_fields(self, memory_id: str, **fields: Any) -> None:
        """Update curation fields (`topic_key`, `supersedes_id`, `version`) of one memory."""
        allowed = {"topic_key", "supersedes_id", "version"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unsupported memory fields: {sorted(bad)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.mem_conn.execute(
            f"UPDATE memories SET {assignments} WHERE id = ?",
            [*fields.values(), memory_id],
        )
        self.mem_conn.commit()

    def replace_memory_text(self, memory_id: str, title: str, body: str) -> None:
        """Rewrite a memory's text in place (used only to redact leaked secrets)."""
        self.mem_conn.execute(
            "UPDATE memories SET title = ?, body = ? WHERE id = ?", (title, body, memory_id)
        )
        self.mem_conn.commit()
        hit = self.struct_conn.execute(
            "SELECT 1 FROM search_fts WHERE entity_type = 'memory' AND entity_id = ?", (memory_id,)
        ).fetchone()
        if hit:
            self.struct_conn.execute(
                "UPDATE search_fts SET title = ?, content = ? WHERE entity_type = 'memory' AND entity_id = ?",
                (title, body, memory_id),
            )
            self.struct_conn.commit()

    def mark_memories_for_node(self, node_id: str, new_status: str) -> list[str]:
        """Update non-global active/needs_review memories anchored to `node_id`."""
        if new_status not in {"stale", "needs_review"}:
            raise ValueError(f"Invalid staleness status: {new_status}")

        eligible_from = ("active", "needs_review") if new_status == "stale" else ("active",)
        placeholders = ",".join("?" for _ in eligible_from)
        rows = self.mem_conn.execute(
            f"""
            SELECT DISTINCT m.id
            FROM memories m
            JOIN memory_links ml ON ml.memory_id = m.id
            WHERE ml.target_id = ?
              AND m.scope != 'global'
              AND m.status IN ({placeholders})
            """,
            [node_id, *eligible_from],
        ).fetchall()

        affected = [r["id"] for r in rows]
        if affected:
            id_placeholders = ",".join("?" for _ in affected)
            self.mem_conn.execute(
                f"UPDATE memories SET status = ? WHERE id IN ({id_placeholders})",
                [new_status, *affected],
            )
            self.mem_conn.commit()
        return affected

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
    @staticmethod
    def _serialize_f32(vec: list[float]) -> bytes:
        return struct.pack(f"{len(vec)}f", *vec)

    def upsert_sparse_vector(
        self, entity_id: str, entity_type: str, tokens: dict[str, float]
    ) -> None:
        self.struct_conn.execute(
            """
            INSERT INTO vec_sparse(entity_id, entity_type, tokens)
            VALUES (?, ?, ?)
            ON CONFLICT(entity_id, entity_type) DO UPDATE SET tokens = excluded.tokens
            """,
            (entity_id, entity_type, json.dumps(tokens, ensure_ascii=False)),
        )

    def search_sparse(
        self,
        query_tokens: dict[str, float],
        *,
        entity_type: str | None = None,
        limit: int = 20,
    ) -> list[tuple[str, str, float]]:
        """Score `vec_sparse` entries by lexical-neural dot product."""
        if not query_tokens:
            return []
        if entity_type:
            rows = self.struct_conn.execute(
                "SELECT entity_id, entity_type, tokens FROM vec_sparse WHERE entity_type = ?",
                (entity_type,),
            ).fetchall()
        else:
            rows = self.struct_conn.execute(
                "SELECT entity_id, entity_type, tokens FROM vec_sparse"
            ).fetchall()

        scored: list[tuple[str, str, float]] = []
        for row in rows:
            doc_tokens: dict[str, float] = json.loads(row["tokens"])
            dot = sum(w * doc_tokens.get(tok, 0.0) for tok, w in query_tokens.items())
            if dot > 0.0:
                scored.append((row["entity_id"], row["entity_type"], float(dot)))
        scored.sort(key=lambda item: item[2], reverse=True)
        return scored[:limit]

    def upsert_code_dense(self, entity_id: str, embedding: list[float]) -> None:
        if not self.vec_loaded:
            return
        self.struct_conn.execute(
            "DELETE FROM vec_dense WHERE entity_type = 'code' AND entity_id = ?",
            (entity_id,),
        )
        self.struct_conn.execute(
            "INSERT INTO vec_dense(entity_id, entity_type, embedding) VALUES (?, 'code', ?)",
            (entity_id, self._serialize_f32(embedding)),
        )

    def copy_code_vectors(self, src_id: str, dst_id: str, dim: int) -> bool:
        """Reuse another branch's embeddings for an identical node. True if fully copied.

        Dense vectors of a different dimension (config changed since) are not reused.
        """
        sparse = self.struct_conn.execute(
            "SELECT tokens FROM vec_sparse WHERE entity_type = 'code' AND entity_id = ?", (src_id,)
        ).fetchone()
        if sparse is None:
            return False
        dense = None
        if self.vec_loaded:
            dense = self.struct_conn.execute(
                "SELECT embedding FROM vec_dense WHERE entity_type = 'code' AND entity_id = ?", (src_id,)
            ).fetchone()
            if dense is None or len(dense[0]) != dim * 4:  # float32
                return False
        self.struct_conn.execute(
            """
            INSERT INTO vec_sparse(entity_id, entity_type, tokens) VALUES (?, 'code', ?)
            ON CONFLICT(entity_id, entity_type) DO UPDATE SET tokens = excluded.tokens
            """,
            (dst_id, sparse[0]),
        )
        if dense is not None:
            self.struct_conn.execute(
                "DELETE FROM vec_dense WHERE entity_type = 'code' AND entity_id = ?", (dst_id,)
            )
            self.struct_conn.execute(
                "INSERT INTO vec_dense(entity_id, entity_type, embedding) VALUES (?, 'code', ?)",
                (dst_id, dense[0]),
            )
        return True

    def search_code_dense(
        self,
        query_embedding: list[float],
        limit: int = 20,
        min_similarity: float = 0.48,
    ) -> list[tuple[str, float]]:
        if not self.vec_loaded or not query_embedding:
            return []
        rows = self.struct_conn.execute(
            """
            SELECT entity_id, distance
            FROM vec_dense
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance
            """,
            (self._serialize_f32(query_embedding), limit),
        ).fetchall()
        results: list[tuple[str, float]] = []
        for r in rows:
            sim = 1.0 / (1.0 + float(r["distance"]))
            if sim >= min_similarity:
                results.append((r["entity_id"], sim))
        return results

    def upsert_memory_dense(self, memory_id: str, embedding: list[float]) -> None:
        if not self.vec_loaded:
            return
        self.mem_conn.execute(
            "DELETE FROM vec_memory_dense WHERE memory_id = ?",
            (memory_id,),
        )
        self.mem_conn.execute(
            "INSERT INTO vec_memory_dense(memory_id, embedding) VALUES (?, ?)",
            (memory_id, self._serialize_f32(embedding)),
        )
        self.mem_conn.commit()

    def search_memory_dense(
        self,
        query_embedding: list[float],
        limit: int = 20,
        min_similarity: float = 0.48,
    ) -> list[tuple[str, float]]:
        if not self.vec_loaded or not query_embedding:
            return []
        rows = self.mem_conn.execute(
            """
            SELECT memory_id, distance
            FROM vec_memory_dense
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance
            """,
            (self._serialize_f32(query_embedding), limit),
        ).fetchall()
        results: list[tuple[str, float]] = []
        for r in rows:
            sim = 1.0 / (1.0 + float(r["distance"]))
            if sim >= min_similarity:
                results.append((r["memory_id"], sim))
        return results

    def get_memories_missing_dense_vec(self) -> list[MemoryRecord]:
        """Return non-superseded memories that do not yet have a `vec_memory_dense` entry."""
        if not self.vec_loaded:
            return []
        rows = self.mem_conn.execute(
            """
            SELECT m.*
            FROM memories m
            WHERE m.status != 'superseded'
              AND m.id NOT IN (SELECT memory_id FROM vec_memory_dense)
            ORDER BY m.id ASC
            """
        ).fetchall()
        return [self._row_to_memory(r, self._get_links_for_memory(r["id"])) for r in rows]

    def get_memory_history(self, memory_id: str) -> list[MemoryRecord]:
        """Return the full chronological version chain containing `memory_id`."""
        current = self.get_memory(memory_id)
        if current is None:
            return []

        root = current
        visited_back: set[str] = {root.id}
        while root.supersedes_id and root.supersedes_id not in visited_back:
            parent = self.get_memory(root.supersedes_id)
            if parent is None:
                break
            visited_back.add(parent.id)
            root = parent

        chain: list[MemoryRecord] = [root]
        visited_fwd: set[str] = {root.id}
        cur_id = root.id
        while True:
            child_row = self.mem_conn.execute(
                "SELECT id FROM memories WHERE supersedes_id = ? ORDER BY version ASC LIMIT 1",
                (cur_id,),
            ).fetchone()
            if child_row is None or child_row["id"] in visited_fwd:
                break
            child = self.get_memory(child_row["id"])
            if child is None:
                break
            visited_fwd.add(child.id)
            chain.append(child)
            cur_id = child.id
        return chain

    # ------------------------------------------------------------------
    # Local token telemetry & estimated savings
    # ------------------------------------------------------------------
    def estimate_files_tokens(self, rel_paths: list[str]) -> int:
        """Estimate full-file token cost (~4 bytes/token) for a set of repo-relative files."""
        total_bytes = 0
        for rel in dict.fromkeys(rel_paths):
            if not rel:
                continue
            full_path = self.repo_root / rel
            if full_path.is_file():
                total_bytes += full_path.stat().st_size
        if total_bytes == 0:
            return 0
        return max(1, (total_bytes + 3) // 4)

    def estimate_line_slice_tokens(
        self, rel_path: str | None, start_line: int | None, end_line: int | None
    ) -> int:
        """Estimate tokens for the targeted `[start_line, end_line]` slice of a file."""
        if not rel_path or start_line is None or end_line is None:
            return 0
        full_path = self.repo_root / rel_path
        if not full_path.is_file():
            return 0
        lines = full_path.read_text(encoding="utf-8", errors="replace").splitlines()
        lo = max(0, int(start_line) - 1)
        hi = min(len(lines), int(end_line))
        slice_text = "\n".join(lines[lo:hi])
        return max(1, (len(slice_text) + 3) // 4) if slice_text else 0

    def record_memory_events(self, memory_ids: Any, event: str, source: str) -> None:
        """Log that memories were surfaced to the agent or explicitly judged (local only)."""
        ids = [m for m in dict.fromkeys(memory_ids) if m]
        if not ids:
            return
        now = utc_now_iso()
        self.struct_conn.executemany(
            "INSERT INTO memory_events(memory_id, event, source, created_at) VALUES (?, ?, ?, ?)",
            [(mid, event, source, now) for mid in ids],
        )
        self.struct_conn.commit()

    def memory_usage(self) -> dict[str, dict[str, Any]]:
        """Per memory: times surfaced, last surfaced, and counts of explicit feedback events."""
        usage: dict[str, dict[str, Any]] = {}
        for r in self.struct_conn.execute(
            """
            SELECT memory_id, event, COUNT(*) AS n, MAX(created_at) AS last_at
            FROM memory_events GROUP BY memory_id, event
            """
        ):
            u = usage.setdefault(r["memory_id"], {"surfaced": 0, "last_surfaced": None, "feedback": {}})
            if r["event"] == "surfaced":
                u["surfaced"], u["last_surfaced"] = r["n"], r["last_at"]
            else:
                u["feedback"][r["event"]] = r["n"]
        return usage

    def record_telemetry(
        self,
        event_type: str,
        *,
        tokens_delivered: int = 0,
        baseline_tokens: int = 0,
        tokens_saved_est: int | None = None,
        gated_skip: int = 0,
        guard_redirect: int = 0,
    ) -> None:
        saved = (
            max(0, int(baseline_tokens) - int(tokens_delivered))
            if tokens_saved_est is None
            else max(0, int(tokens_saved_est))
        )
        self.struct_conn.execute(
            """
            INSERT INTO telemetry_events(
                event_type, tokens_delivered, baseline_tokens,
                tokens_saved_est, gated_skip, guard_redirect, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_type,
                int(tokens_delivered),
                int(baseline_tokens),
                saved,
                int(gated_skip),
                int(guard_redirect),
                utc_now_iso(),
            ),
        )
        self.struct_conn.commit()

    def get_telemetry_summary(self) -> dict[str, Any]:
        """Aggregate local token usage, estimated savings vs full-file reads, and gating stats."""
        agg = self.struct_conn.execute(
            """
            SELECT
                COUNT(*) AS events,
                COALESCE(SUM(tokens_delivered), 0) AS tokens_delivered,
                COALESCE(SUM(baseline_tokens), 0) AS baseline_tokens,
                COALESCE(SUM(tokens_saved_est), 0) AS estimated_tokens_saved,
                COALESCE(SUM(gated_skip), 0) AS gated_skips,
                COALESCE(SUM(guard_redirect), 0) AS guard_redirects
            FROM telemetry_events
            """
        ).fetchone()
        by_type_rows = self.struct_conn.execute(
            """
            SELECT
                event_type,
                COUNT(*) AS events,
                COALESCE(SUM(tokens_delivered), 0) AS tokens_delivered,
                COALESCE(SUM(baseline_tokens), 0) AS baseline_tokens,
                COALESCE(SUM(tokens_saved_est), 0) AS estimated_tokens_saved,
                COALESCE(SUM(gated_skip), 0) AS gated_skips,
                COALESCE(SUM(guard_redirect), 0) AS guard_redirects
            FROM telemetry_events
            GROUP BY event_type
            ORDER BY events DESC, event_type ASC
            """
        ).fetchall()
        baseline = int(agg["baseline_tokens"])
        saved = int(agg["estimated_tokens_saved"])
        pct = round((saved / baseline) * 100.0, 1) if baseline > 0 else 0.0
        return {
            "events": int(agg["events"]),
            "tokens_delivered": int(agg["tokens_delivered"]),
            "baseline_tokens": baseline,
            "estimated_tokens_saved": saved,
            "estimated_savings_pct": pct,
            "gated_skips": int(agg["gated_skips"]),
            "guard_redirects": int(agg["guard_redirects"]),
            "by_event": [dict(r) for r in by_type_rows],
        }
