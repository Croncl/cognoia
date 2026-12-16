"""State shared by the `CognoiaDB` mixins: the two connections and what was loaded."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from cognoia.config import CognoiaConfig


class StoreBase:
    """Attributes `CognoiaDB.__init__` sets; the mixins only read them."""

    repo_root: Path
    config: CognoiaConfig
    struct_conn: sqlite3.Connection
    mem_conn: sqlite3.Connection
    vec_loaded: bool

    # ------------------------------------------------------------------
    # search_fts rows by entity (ADR-068)
    # ------------------------------------------------------------------
    # FTS5 has no index on its columns: `DELETE FROM search_fts WHERE entity_id IN (...)` reads
    # the whole table, about 2 s per file on a kernel-sized index. `search_fts_ids` maps each
    # entity to the rowid of its row, so deletes and updates go straight to it.

    def fts_insert(self, entity_type: str, entity_id: str, title: str, content: str) -> None:
        cur = self.struct_conn.execute(
            "INSERT INTO search_fts(entity_type, entity_id, title, content) VALUES (?, ?, ?, ?)",
            (entity_type, entity_id, title, content),
        )
        self.struct_conn.execute(
            "INSERT OR REPLACE INTO search_fts_ids(rid, entity_type, entity_id) VALUES (?, ?, ?)",
            (cur.lastrowid, entity_type, entity_id),
        )

    def fts_delete(self, entity_type: str, entity_ids: list[str] | set[str]) -> None:
        ids = list(entity_ids)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            rids = [
                r[0]
                for r in self.struct_conn.execute(
                    f"SELECT rid FROM search_fts_ids WHERE entity_type = ? AND entity_id IN ({marks})",
                    [entity_type, *chunk],
                )
            ]
            if not rids:
                continue
            rmarks = ",".join("?" * len(rids))
            # The entity filter guards against a rowid that a version without the map reused.
            self.struct_conn.execute(
                f"DELETE FROM search_fts WHERE rowid IN ({rmarks}) "
                f"AND entity_type = ? AND entity_id IN ({marks})",
                [*rids, entity_type, *chunk],
            )
            self.struct_conn.execute(f"DELETE FROM search_fts_ids WHERE rid IN ({rmarks})", rids)

    def fts_update(self, entity_type: str, entity_id: str, title: str, content: str) -> bool:
        """Rewrite the entity's FTS text in place; False when it has no row."""
        rids = [
            r[0]
            for r in self.struct_conn.execute(
                "SELECT rid FROM search_fts_ids WHERE entity_type = ? AND entity_id = ?",
                (entity_type, entity_id),
            )
        ]
        if not rids:
            return False
        rmarks = ",".join("?" * len(rids))
        cur = self.struct_conn.execute(
            f"UPDATE search_fts SET title = ?, content = ? WHERE rowid IN ({rmarks}) "
            "AND entity_type = ? AND entity_id = ?",
            [title, content, *rids, entity_type, entity_id],
        )
        return cur.rowcount > 0

    def sync_fts_ids(self, rebuild: bool = False) -> int:
        """Map the search_fts rows written without the map (by a version before ADR-068): new
        rows always get a rowid above the last mapped one, so only those are read.
        `rebuild` maps the whole table again (`cognoia doctor --fix`)."""
        if rebuild:
            self.struct_conn.execute("DELETE FROM search_fts_ids")
        mapped = self.struct_conn.execute("SELECT max(rid) FROM search_fts_ids").fetchone()[0] or 0
        top = self.struct_conn.execute("SELECT max(rowid) FROM search_fts").fetchone()[0] or 0
        if top <= mapped:
            return 0
        cur = self.struct_conn.execute(
            "INSERT OR REPLACE INTO search_fts_ids(rid, entity_type, entity_id) "
            "SELECT rowid, entity_type, entity_id FROM search_fts WHERE rowid > ?",
            (mapped,),
        )
        return cur.rowcount
