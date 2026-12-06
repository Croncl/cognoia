"""Tests for hybrid retrieval (FTS5 + sparse + sqlite-vec dense + RRF + gating + ColBERT)."""

from __future__ import annotations

import math
from pathlib import Path

from syngraph.ast_engine.indexer import index_repository
from syngraph.config import SynGraphConfig
from syngraph.memory_engine.embeddings import EncodedBatch
from syngraph.memory_engine.lifecycle import get_history, store_memory
from syngraph.memory_engine.retriever import HybridRetriever
from syngraph.storage.db import SynGraphDB


class FakeMultiRepEmbedder:
    """Deterministic local embedder mimicking BGE-M3 dense + sparse + ColBERT."""

    def __init__(self, dim: int = 8) -> None:
        self.dim = dim

    def _dense_for(self, text: str) -> list[float]:
        low = text.lower()
        vec = [0.0] * self.dim
        if "oauth" in low or "auth" in low or "token" in low or "login" in low:
            vec[0] = 1.0
        if "cache" in low or "redis" in low or "ttl" in low:
            vec[1] = 1.0
        if "sql" in low or "postgres" in low or "migration" in low:
            vec[2] = 1.0
        if sum(vec) == 0.0:
            vec[self.dim - 1] = 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]

    def _sparse_for(self, text: str) -> dict[str, float]:
        weights: dict[str, float] = {}
        for tok in text.lower().replace("(", " ").replace(")", " ").split():
            clean = tok.strip(":.,")
            if clean:
                weights[clean] = weights.get(clean, 0.0) + 1.0
        return weights

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        return EncodedBatch(
            dense=[self._dense_for(t) for t in texts],
            sparse=[self._sparse_for(t) for t in texts],
        )

    def encode_memories(self, texts: list[str]) -> list[list[float]]:
        return [self._dense_for(t) for t in texts]

    def encode_query(
        self,
        query: str,
        *,
        include_dense: bool = True,
        include_sparse: bool = True,
    ) -> tuple[list[float] | None, dict[str, float]]:
        return (
            self._dense_for(query) if include_dense else None,
            self._sparse_for(query) if include_sparse else {},
        )

    def rerank_colbert(self, query: str, documents: list[str]) -> list[float]:
        q_words = set(query.lower().split())
        scores: list[float] = []
        for doc in documents:
            if "tenant" in doc.lower():
                scores.append(0.91)
            else:
                overlap = len(q_words & set(doc.lower().split()))
                scores.append(0.2 + 0.1 * overlap)
        return scores


def test_exact_symbol_and_rrf_with_sqlite_vec(tmp_path: Path) -> None:
    src = tmp_path / "auth.py"
    src.write_text(
        "def verify_jwt_session(token: str) -> bool:\n    return bool(token)\n",
        encoding="utf-8",
    )

    cfg = SynGraphConfig(mode="standard", embedding_dim=8, use_vec=True)
    summary = index_repository(tmp_path, full=True, enable_vec=True, cfg=cfg)
    embedder = FakeMultiRepEmbedder(dim=8)

    with SynGraphDB(tmp_path, config=cfg, enable_vec=True) as db:
        assert db.vec_loaded is True
        # Populate code sparse + dense vectors
        for row in db.get_all_nodes(summary.branch):
            text = f"{row['name']} {row['signature'] or ''}"
            batch = embedder.encode_code([text])
            db.upsert_sparse_vector(row["id"], "code", batch.sparse[0])
            db.upsert_code_dense(row["id"], batch.dense[0])
        db.commit_structure()

        # Store a memory whose wording differs lexically ("oauth credentials")
        m1 = store_memory(
            db,
            kind="decision",
            title="OAuth credential validation",
            body="Always validate tenant claim before trusting OAuth credentials.",
            branch=summary.branch,
            scope="global",
            embedder=embedder,
        )
        m2 = store_memory(
            db,
            kind="decision",
            title="OAuth credential validation v2",
            body="Always validate tenant claim and expiry before trusting OAuth credentials.",
            branch=summary.branch,
            scope="global",
            supersedes_id=m1,
            embedder=embedder,
        )

        retriever = HybridRetriever(db, embedder=embedder)

        # Stage 1: Exact symbol match -> STRONG immediately
        exact_res = retriever.search("verify_jwt_session", branch=summary.branch)
        assert exact_res.confidence == "STRONG"
        assert exact_res.hits[0].match_reason == "exact_symbol"

        # Stage 2: Semantic query hits via FTS5 + dense sqlite-vec -> STRONG
        sem_res = retriever.search("oauth credentials", branch=summary.branch, scope="memory")
        assert sem_res.confidence == "STRONG"
        assert sem_res.hits[0].entity_id == m2

        # History chain returns [m1, m2]
        history = get_history(db, m2)
        assert [h.id for h in history] == [m1, m2]

        # Unknown query -> MISS
        miss_res = retriever.search("zzzz_nonexistent_xyz_999", branch=summary.branch)
        assert miss_res.confidence == "MISS"
        assert miss_res.hits == []


def test_colbert_tie_breaker_promotes_weak_result(tmp_path: Path) -> None:
    cfg = SynGraphConfig(mode="standard", embedding_dim=8, use_vec=False)
    embedder = FakeMultiRepEmbedder(dim=8)

    with SynGraphDB(tmp_path, config=cfg, enable_vec=False) as db:
        db.create_memory(
            kind="gotcha",
            title="Redis timeout note",
            body="Set Redis socket timeout to 2 seconds.",
            branch="main",
            scope="global",
        )
        db.create_memory(
            kind="gotcha",
            title="Tenant isolation rule",
            body="Include tenant prefix in every Redis key.",
            branch="main",
            scope="global",
        )

        # Configure thresholds so single-channel FTS5 returns WEAK, then ColBERT promotes
        retriever = HybridRetriever(
            db,
            embedder=embedder,
            strong_threshold=0.025,
            weak_threshold=0.010,
            colbert_promote_threshold=0.80,
        )
        weak_res = retriever.search("Redis", branch="main", scope="memory", rerank=False)
        assert weak_res.confidence == "WEAK"

        promoted = retriever.search("Redis", branch="main", scope="memory", rerank=True)
        assert promoted.reranked is True
        assert promoted.confidence == "STRONG"
        assert "Tenant" in promoted.hits[0].title

        fast_res = retriever.fast_prompt_recall("Redis", branch="main", limit=2)
        assert fast_res.query_profile == "fast_prompt"
        assert len(fast_res.hits) <= 2
