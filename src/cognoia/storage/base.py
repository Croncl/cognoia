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
        """Add the entity's FTS row and map its rowid for fast deletes; the caller commits."""
        cur = self.struct_conn.execute(
            "INSERT INTO search_fts(entity_type, entity_id, title, content) VALUES (?, ?, ?, ?)",
            (entity_type, entity_id, title, content),
        )
        self.struct_conn.execute(
            "INSERT OR REPLACE INTO search_fts_ids(rid, entity_type, entity_id) VALUES (?, ?, ?)",
            (cur.lastrowid, entity_type, entity_id),
        )

    def fts_delete(self, entity_type: str, entity_ids: list[str] | set[str]) -> None:
        """Delete the entities' FTS rows via the rowid map, 500 ids at a time; the caller commits."""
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

    # ------------------------------------------------------------------
    # vec_dense rows by entity (ADR-069)
    # ------------------------------------------------------------------
    # sqlite-vec (vec0) does not index metadata columns either: a lookup by entity_id reads
    # every row, 3.3 s at a million vectors, paid on each vector written. Only `rowid = ?` is
    # a point lookup (`rowid IN (...)` scans as well), so `vec_dense_ids` maps each entity to
    # its rowids and each row is read or deleted on its own, checked against the table.

    def _dense_owner(self, rid: int) -> tuple[str, str] | None:
        row = self.struct_conn.execute(
            "SELECT entity_type, entity_id FROM vec_dense WHERE rowid = ?", (rid,)
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def dense_insert(self, entity_type: str, entity_id: str, embedding: bytes) -> None:
        """Store the entity's embedding and map its rowid for fast deletes; the caller commits."""
        cur = self.struct_conn.execute(
            "INSERT INTO vec_dense(entity_id, entity_type, embedding) VALUES (?, ?, ?)",
            (entity_id, entity_type, embedding),
        )
        self.struct_conn.execute(
            "INSERT OR REPLACE INTO vec_dense_ids(rid, entity_type, entity_id) VALUES (?, ?, ?)",
            (cur.lastrowid, entity_type, entity_id),
        )

    def dense_get(self, entity_type: str, entity_id: str) -> bytes | None:
        """The entity's stored embedding, or None."""
        for (rid,) in self.struct_conn.execute(
            "SELECT rid FROM vec_dense_ids WHERE entity_type = ? AND entity_id = ?",
            (entity_type, entity_id),
        ).fetchall():
            row = self.struct_conn.execute(
                "SELECT entity_type, entity_id, embedding FROM vec_dense WHERE rowid = ?", (rid,)
            ).fetchone()
            if row is not None and (row[0], row[1]) == (entity_type, entity_id):
                return row[2]
        return None

    def dense_delete(self, entity_type: str, entity_ids: list[str] | set[str]) -> None:
        """Delete the entities' vectors via the rowid map, 500 ids at a time; the caller commits."""
        ids = list(entity_ids)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            rows = self.struct_conn.execute(
                f"SELECT rid, entity_id FROM vec_dense_ids WHERE entity_type = ? "
                f"AND entity_id IN ({','.join('?' * len(chunk))})",
                [entity_type, *chunk],
            ).fetchall()
            for rid, entity_id in rows:
                owner = self._dense_owner(rid)
                if owner == (entity_type, entity_id):
                    self.struct_conn.execute("DELETE FROM vec_dense WHERE rowid = ?", (rid,))
                    self.struct_conn.execute("DELETE FROM vec_dense_ids WHERE rid = ?", (rid,))
                elif owner is None:
                    self.struct_conn.execute("DELETE FROM vec_dense_ids WHERE rid = ?", (rid,))
                else:  # rowid reused by a version without the map: point it at its real owner
                    self.struct_conn.execute(
                        "UPDATE vec_dense_ids SET entity_type = ?, entity_id = ? WHERE rid = ?",
                        (*owner, rid),
                    )

    def sync_dense_ids(self, rebuild: bool = False) -> int:
        """Map the vec_dense rows written without the map (before ADR-069). Reading vec0 by
        rowid range still scans it, so this runs only when the table holds a rowid above the
        last mapped one (its `_rowids` shadow table gives the top without a scan)."""
        if not self.vec_loaded:
            return 0
        if rebuild:
            self.struct_conn.execute("DELETE FROM vec_dense_ids")
        mapped = self.struct_conn.execute("SELECT max(rid) FROM vec_dense_ids").fetchone()[0] or 0
        try:
            top = self.struct_conn.execute("SELECT max(rowid) FROM vec_dense_rowids").fetchone()[0]
        except sqlite3.Error:  # a sqlite-vec without that shadow table
            top = self.struct_conn.execute("SELECT max(rowid) FROM vec_dense").fetchone()[0]
        if (top or 0) <= mapped:
            return 0
        cur = self.struct_conn.execute(
            "INSERT OR REPLACE INTO vec_dense_ids(rid, entity_type, entity_id) "
            "SELECT rowid, entity_type, entity_id FROM vec_dense WHERE rowid > ?",
            (mapped,),
        )
        return cur.rowcount
