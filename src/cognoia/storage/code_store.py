"""Files, code nodes, edges, full-text search and index state in `structure.db`.

A mixin of `CognoiaDB`: use it through `CognoiaDB`, never alone.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping

from cognoia.storage.base import StoreBase
from cognoia.storage.records import CodeEdgeInput, CodeNodeInput, _sanitize_fts_query, utc_now_iso


class CodeGraphStore(StoreBase):
    """Files, code nodes, their edges, FTS search and index state of `structure.db`."""

    def get_meta(self, key: str) -> str | None:
        """Value stored under `key` in the `meta` table (index_format, vec_model, vec_pending:*,
        data_refs:*), or None."""
        row = self.struct_conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def delete_meta(self, key: str) -> None:
        """Remove the `meta` entry `key`."""
        self.struct_conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        self.struct_conn.commit()

    def set_meta(self, key: str, value: str) -> None:
        """Insert or replace the `meta` entry `key`."""
        self.struct_conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.struct_conn.commit()

    def get_index_state(self, branch: str) -> sqlite3.Row | None:
        """Last fully indexed commit of `branch` (branch, last_commit_sha, updated_at), or None
        when the branch was never fully indexed."""
        return self.struct_conn.execute(
            "SELECT branch, last_commit_sha, updated_at FROM index_state WHERE branch = ?",
            (branch,),
        ).fetchone()

    def clear_index_state(self, branch: str) -> None:
        """Mark `branch` as not fully indexed (committed with the next structure commit)."""
        self.struct_conn.execute("DELETE FROM index_state WHERE branch = ?", (branch,))

    def set_index_state(self, branch: str, commit_sha: str) -> None:
        """Record `branch` as fully indexed up to `commit_sha`, stamping the time."""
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
        """Stored files of `branch` keyed by repo-relative path (id, path, file_hash, kind,
        language), for hash comparison during refresh and reindex."""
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
        """Insert or update the `files` row of (branch, path); returns its id."""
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
            self.fts_delete("code", node_ids)
            self.struct_conn.execute(
                f"DELETE FROM vec_sparse WHERE entity_type = 'code' AND entity_id IN ({placeholders})",
                node_ids,
            )
            if self.vec_loaded:
                self.dense_delete("code", node_ids)
        self.struct_conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
        self.struct_conn.commit()
        return node_ids

    # ------------------------------------------------------------------
    # Code nodes & edges
    # ------------------------------------------------------------------

    def get_nodes_for_file(self, file_id: int) -> dict[str, sqlite3.Row]:
        """Stored nodes of one file keyed by node id."""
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
            self.fts_delete("code", old_list)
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
            self.fts_insert("code", node.id, node.name, node.content_for_fts or (node.signature or node.name))

        for edge in surviving_edges:
            if edge["dst_id"] in new_ids:
                self.struct_conn.execute(
                    """
                    INSERT OR IGNORE INTO code_edges(src_id, dst_id, edge_type, confidence, source)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (edge["src_id"], edge["dst_id"], edge["edge_type"], edge["confidence"], edge["source"]),
                )

    def add_missing_nodes(self, file_id: int, nodes: list[CodeNodeInput]) -> list[CodeNodeInput]:
        """Insert the nodes of `file_id` that are not stored yet, leaving the others (and their
        edges and embeddings) alone. Returns the inserted ones."""
        have = set(self.get_nodes_for_file(file_id))
        added = [n for n in nodes if n.id not in have]
        for node in added:
            cur = self.struct_conn.execute(
                """
                INSERT OR IGNORE INTO code_nodes(
                    id, branch, file_id, kind, name, signature,
                    start_line, end_line, signature_hash, body_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (node.id, node.branch, file_id, node.kind, node.name, node.signature,
                 node.start_line, node.end_line, node.signature_hash, node.body_hash),
            )
            if cur.rowcount:
                self.fts_insert("code", node.id, node.name, node.content_for_fts or (node.signature or node.name))
        return added

    def replace_data_refs(self, file_id: int, refs: list) -> None:
        """Store what one file does with tables, models and AI libraries (`DataRef`s, ADR-050)."""
        self.struct_conn.execute("DELETE FROM data_refs WHERE file_id = ?", (file_id,))
        self.struct_conn.executemany(
            """
            INSERT INTO data_refs(file_id, node_id, kind, name, op, line, engine, detail, dim)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(file_id, r.node_id, r.kind, r.name, r.op, r.line, r.engine, r.detail, r.dim) for r in refs],
        )

    def get_data_refs(self, branch: str) -> list[sqlite3.Row]:
        """Every data/AI reference of a branch, with the file path and the holder's name."""
        return self.struct_conn.execute(
            """
            SELECT d.node_id, d.kind, d.name, d.op, d.line, d.engine, d.detail, d.dim,
                   f.path AS file_path, cn.name AS symbol, cn.kind AS symbol_kind
            FROM data_refs d
            JOIN files f ON f.id = d.file_id
            LEFT JOIN code_nodes cn ON cn.id = d.node_id
            WHERE f.branch = ?
            ORDER BY f.path, d.line
            """,
            (branch,),
        ).fetchall()

    def upsert_edges(self, edges: list[CodeEdgeInput]) -> int:
        """Insert edges whose endpoints both exist in `code_nodes`."""
        if not edges:
            return 0
        existing = {r[0] for r in self.struct_conn.execute("SELECT id FROM code_nodes")}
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

    def replace_unlinked_calls(self, branch: str, by_file: Mapping[str, Mapping[str, int]]) -> None:
        """Store, for each file just resolved, how many of its functions call each name unlinked."""
        ids = {path: int(row["id"]) for path, row in self.get_files_map(branch).items() if path in by_file}
        self.struct_conn.executemany("DELETE FROM unlinked_calls WHERE file_id = ?", [(i,) for i in ids.values()])
        self.struct_conn.executemany(
            "INSERT INTO unlinked_calls(file_id, name, calls) VALUES (?, ?, ?)",
            [(ids[path], name, n) for path, names in by_file.items() if path in ids for name, n in names.items()],
        )

    def unlinked_callers(self, branch: str, names: Iterable[str]) -> dict[str, list[tuple[str, int]]]:
        """Per name, the files with calls to it on objects of unknown type, most calls first."""
        out: dict[str, list[tuple[str, int]]] = {}
        wanted = sorted(set(names))
        for i in range(0, len(wanted), 500):
            chunk = wanted[i : i + 500]
            for name, path, calls in self.struct_conn.execute(
                f"""
                SELECT u.name, f.path, u.calls FROM unlinked_calls u JOIN files f ON f.id = u.file_id
                WHERE f.branch = ? AND u.name IN ({",".join("?" * len(chunk))}) ORDER BY u.calls DESC, f.path
                """,
                (branch, *chunk),
            ):
                out.setdefault(name, []).append((path, calls))
        return out

    def delete_call_edges(self, branch: str) -> None:
        """Drop the branch's CALLS edges before they are all resolved again with newer rules."""
        self.struct_conn.execute(
            "DELETE FROM code_edges WHERE edge_type = 'CALLS' AND src_id IN (SELECT id FROM code_nodes WHERE branch = ?)",
            (branch,),
        )

    def commit_structure(self) -> None:
        """Commit the pending `structure.db` writes (no write lock held between calls)."""
        self.struct_conn.commit()

    def list_indexed_branches(self) -> list[str]:
        """Branches with an index_state row or any stored file, sorted."""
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
        self.fts_delete("code", node_ids)
        if self.vec_loaded:
            self.dense_delete("code", node_ids)
        # Chunked: a large repo has far more nodes than SQLite's bound-variable limit (32766).
        for i in range(0, len(node_ids), 500):
            chunk = node_ids[i : i + 500]
            self.struct_conn.execute(
                f"DELETE FROM vec_sparse WHERE entity_type = 'code' AND entity_id IN ({','.join('?' * len(chunk))})",
                chunk,
            )
        self.struct_conn.execute("DELETE FROM files WHERE branch = ?", (branch,))
        self.struct_conn.execute("DELETE FROM index_state WHERE branch = ?", (branch,))
        self.struct_conn.commit()

    def find_nodes_by_name(self, name: str, branch: str | None = None) -> list[sqlite3.Row]:
        """Nodes whose name is exactly `name` (optionally only in `branch`), with their file path."""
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
        """One node by id, with its file path, or None."""
        return self.struct_conn.execute(
            """
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.id = ?
            """,
            (node_id,),
        ).fetchone()

    def existing_node_ids(self, ids: list[str]) -> set[str]:
        """Those of `ids` that are in the graph."""
        rows = self.struct_conn.execute(
            "SELECT id FROM code_nodes WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)
        ).fetchall()
        return {r["id"] for r in rows}

    def nodes_with_body(self, branch: str, body_hashes: Iterable[str]) -> list[sqlite3.Row]:
        """Nodes of `branch` (id, kind, body_hash) whose code has one of these hashes."""
        return self.struct_conn.execute(
            """
            SELECT id, kind, body_hash FROM code_nodes
            WHERE branch = ? AND body_hash IN (SELECT value FROM json_each(?))
            """,
            (branch, json.dumps(sorted(body_hashes))),
        ).fetchall()

    @staticmethod
    def _path_filter(column: str, path_prefix: str | None) -> tuple[str, list[str]]:
        """SQL condition keeping the files at or under `path_prefix` (a folder or one file)."""
        prefix = (path_prefix or "").strip().strip("/")
        if not prefix or prefix == ".":
            return "", []
        esc = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f" AND ({column} = ? OR {column} LIKE ? ESCAPE '\\')", [prefix, f"{esc}/%"]

    def get_all_nodes(self, branch: str, path_prefix: str | None = None) -> list[sqlite3.Row]:
        """All nodes of `branch`, each with its file path; `path_prefix` keeps files at or under
        that folder or file."""
        return self.iter_all_nodes(branch, path_prefix).fetchall()

    def iter_all_nodes(self, branch: str, path_prefix: str | None = None) -> sqlite3.Cursor:
        """Same rows and order as `get_all_nodes`, read as they are used (a kernel has ~1M)."""
        cond, args = self._path_filter("f.path", path_prefix)
        return self.struct_conn.execute(
            f"""
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.branch = ?{cond}
            """,
            (branch, *args),
        )

    def get_all_edges(self, branch: str, path_prefix: str | None = None) -> list[sqlite3.Row]:
        """Edges of the branch; with `path_prefix`, only those with both ends under it."""
        return self.iter_all_edges(branch, path_prefix).fetchall()

    def iter_all_edges(self, branch: str, path_prefix: str | None = None) -> sqlite3.Cursor:
        """Same rows and order as `get_all_edges`, read as they are used."""
        cond_s, args_s = self._path_filter("fs.path", path_prefix)
        cond_d, args_d = self._path_filter("fd.path", path_prefix)
        if not cond_s:
            return self.struct_conn.execute(
                """
                SELECT ce.*
                FROM code_edges ce
                JOIN code_nodes src ON src.id = ce.src_id
                WHERE src.branch = ?
                """,
                (branch,),
            )
        return self.struct_conn.execute(
            f"""
            SELECT ce.*
            FROM code_edges ce
            JOIN code_nodes src ON src.id = ce.src_id
            JOIN files fs ON fs.id = src.file_id
            JOIN code_nodes dst ON dst.id = ce.dst_id
            JOIN files fd ON fd.id = dst.file_id
            WHERE src.branch = ?{cond_s}{cond_d}
            """,
            (branch, *args_s, *args_d),
        )

    def count_symbols(self, branch: str) -> int:
        """Number of non-file nodes of `branch`."""
        return self.struct_conn.execute(
            "SELECT COUNT(*) FROM code_nodes WHERE branch = ? AND kind != 'file'", (branch,)
        ).fetchone()[0]

    # ------------------------------------------------------------------
    # Search FTS5
    # ------------------------------------------------------------------

    def search_fts(
        self,
        query: str,
        entity_type: str | None = None,
        limit: int = 10,
    ) -> list[sqlite3.Row]:
        """FTS5 matches of `query`, bm25-ranked; `entity_type` restricts the entity kind."""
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
