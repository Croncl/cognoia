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
