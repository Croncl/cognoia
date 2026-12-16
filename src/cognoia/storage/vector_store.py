"""Sparse and dense (sqlite-vec) vectors for code nodes and memories.

A mixin of `CognoiaDB`: use it through `CognoiaDB`, never alone.
"""

from __future__ import annotations

import json
import struct

from cognoia.storage.base import StoreBase
from cognoia.storage.records import MemoryRecord


class VectorStore(StoreBase):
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

    def has_code_vectors(self, entity_id: str, dim: int) -> bool:
        """True if the node has its sparse vector and, with sqlite-vec loaded, a dense one of `dim`."""
        if self.struct_conn.execute(
            "SELECT 1 FROM vec_sparse WHERE entity_type = 'code' AND entity_id = ?", (entity_id,)
        ).fetchone() is None:
            return False
        if not self.vec_loaded:
            return True
        dense = self.struct_conn.execute(
            "SELECT embedding FROM vec_dense WHERE entity_type = 'code' AND entity_id = ?", (entity_id,)
        ).fetchone()
        return dense is not None and len(dense[0]) == dim * 4

    def get_vec_keys(self, entity_ids: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for i in range(0, len(entity_ids), 500):
            chunk = entity_ids[i : i + 500]
            rows = self.struct_conn.execute(
                f"SELECT entity_id, text_key FROM vec_keys WHERE entity_id IN ({','.join('?' * len(chunk))})",
                chunk,
            ).fetchall()
            out.update({r[0]: r[1] for r in rows})
        return out

    def set_vec_key(self, entity_id: str, text_key: str) -> None:
        self.struct_conn.execute(
            "INSERT INTO vec_keys(entity_id, text_key) VALUES (?, ?) "
            "ON CONFLICT(entity_id) DO UPDATE SET text_key = excluded.text_key",
            (entity_id, text_key),
        )

    def vec_key_donors(self, text_key: str, exclude: str) -> list[str]:
        """Other nodes whose vectors were made from exactly the same text."""
        rows = self.struct_conn.execute(
            "SELECT entity_id FROM vec_keys WHERE text_key = ? AND entity_id != ? LIMIT 5",
            (text_key, exclude),
        ).fetchall()
        return [r[0] for r in rows]

    def code_vectors_without_key(self, branch: str) -> list[tuple[str, str, str | None, str]]:
        """(id, name, signature, stored FTS text) of the branch's nodes that have vectors but
        no key yet (indexed before ADR-052). Files of a live refresh (`lite:` hash) are left
        out: their text was replaced without re-encoding, so it no longer matches the vector."""
        rows = self.struct_conn.execute(
            """
            SELECT n.id, n.name, n.signature, s.content
            FROM code_nodes n
            JOIN files f ON f.id = n.file_id
            JOIN vec_sparse v ON v.entity_type = 'code' AND v.entity_id = n.id
            JOIN search_fts s ON s.entity_type = 'code' AND s.entity_id = n.id
            LEFT JOIN vec_keys k ON k.entity_id = n.id
            WHERE n.branch = ? AND k.entity_id IS NULL AND f.file_hash NOT LIKE 'lite:%'
            """,
            (branch,),
        ).fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def drop_unkeyed_code_vectors(self, entity_ids: list[str] | set[str]) -> None:
        """Before a file's nodes are replaced: vectors with no key can only be trusted while
        their text is the one stored, so they go when the file is extracted again."""
        ids = sorted(entity_ids)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            unkeyed = f"entity_id IN ({marks}) AND entity_id NOT IN (SELECT entity_id FROM vec_keys)"
            self.struct_conn.execute(f"DELETE FROM vec_sparse WHERE entity_type = 'code' AND {unkeyed}", chunk)
            if self.vec_loaded:
                gone = [r[0] for r in self.struct_conn.execute(
                    f"SELECT entity_id FROM vec_dense WHERE entity_type = 'code' AND {unkeyed}", chunk).fetchall()]
                if gone:
                    self.struct_conn.execute(
                        f"DELETE FROM vec_dense WHERE entity_type = 'code' AND entity_id IN ({','.join('?' * len(gone))})",
                        gone,
                    )

    def code_texts_for_branch(
        self, branch: str, path_prefix: str | None = None
    ) -> list[tuple[str, str, str | None, str]]:
        """(id, name, signature, stored FTS text) of every code node of the branch, or only of
        the files under the folder `path_prefix` (vectors by folder, ADR-054)."""
        sql = """
            SELECT n.id, n.name, n.signature, s.content FROM code_nodes n
            JOIN search_fts s ON s.entity_type = 'code' AND s.entity_id = n.id
            WHERE n.branch = ?
        """
        params: list[str] = [branch]
        prefix = (path_prefix or "").strip().strip("/")
        if prefix and prefix != ".":
            sql += " AND n.file_id IN (SELECT id FROM files WHERE branch = ? AND (path = ? OR path LIKE ? ESCAPE '\\'))"
            escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params += [branch, prefix, f"{escaped}/%"]
        rows = self.struct_conn.execute(sql, params).fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def count_code_vectors(self, branch: str, path_prefix: str | None = None) -> tuple[int, int]:
        """(nodes with a vector key, nodes) of the branch or of a folder."""
        ids = [c[0] for c in self.code_texts_for_branch(branch, path_prefix)]
        return len(self.get_vec_keys(ids)), len(ids)

    def clear_all_vectors(self) -> None:
        """Drop every code and memory vector and key: they were made by another model or backend,
        and mixing two embedding spaces in one search gives meaningless similarities."""
        self.struct_conn.execute("DELETE FROM vec_sparse")
        self.struct_conn.execute("DELETE FROM vec_keys")
        if self.vec_loaded:
            self.struct_conn.execute("DELETE FROM vec_dense")
            self.mem_conn.execute("DELETE FROM vec_memory_dense")
        self.struct_conn.commit()
        self.mem_conn.commit()

    def prune_orphan_code_vectors(self) -> int:
        """Drop vectors and keys of code nodes that no longer exist (a renamed or removed
        symbol: `replace_file_nodes` keeps them so a moved symbol can still reuse them)."""
        orphan = "entity_id NOT IN (SELECT id FROM code_nodes)"
        n = self.struct_conn.execute(f"DELETE FROM vec_sparse WHERE entity_type = 'code' AND {orphan}").rowcount
        if self.vec_loaded:
            ids = [r[0] for r in self.struct_conn.execute(
                f"SELECT entity_id FROM vec_dense WHERE entity_type = 'code' AND {orphan}").fetchall()]
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                self.struct_conn.execute(
                    f"DELETE FROM vec_dense WHERE entity_type = 'code' AND entity_id IN ({','.join('?' * len(chunk))})",
                    chunk,
                )
        self.struct_conn.execute(f"DELETE FROM vec_keys WHERE {orphan}")
        return n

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
