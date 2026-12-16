"""4-stage hybrid retriever: Exact symbol -> FTS5 + Sparse + Dense RRF -> Gating -> ColBERT."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from cognoia.fault import log_error
from cognoia.memory_engine.embeddings import EmbedderProtocol
from cognoia.memory_engine.protocol import memory_summary
from cognoia.storage.db import CognoiaDB

ConfidenceLevel = Literal["STRONG", "WEAK", "MISS"]
RRF_K = 60


@dataclass
class SearchHit:
    entity_type: str  # 'code' | 'memory'
    entity_id: str
    title: str
    summary: str
    score: float
    match_reason: str
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    status: str | None = None


@dataclass
class RetrievalResult:
    confidence: ConfidenceLevel
    hits: list[SearchHit] = field(default_factory=list)
    query_profile: str = "full"  # 'full' | 'fast_prompt'
    reranked: bool = False


BROAD_NODE_KINDS = ("doc_section", "file")
BROAD_NODE_WEIGHT = 0.7
# Most broad hits (doc sections, whole files, tests) placed ahead of the symbols, per scope; the
# rest move behind them and only fill slots nothing else can. The 0.7 weight alone still let docs
# take ~3.5 of 6 slots on code questions. Scope "all" keeps one, since a README section can be the
# answer ("how do I remove it"). Measured in ADR-066. None = no cap.
BROAD_HIT_CAP: dict[str, int | None] = {"code": 0, "all": 1, "memory": None}


_TEST_PATH = re.compile(r"(^|/)(tests?/|test_[^/]*$|[^/]*_test\.\w+$|conftest\.py$)")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def extract_identifiers(text: str) -> list[str]:
    """Tokens that look like code names: snake_case, camelCase/PascalCase or dotted.

    Plain words are left out on purpose: in Portuguese prompts words like "buscar" or
    "construir" are also function names, and pinning them would hijack ordinary questions.
    """
    found: list[str] = []
    for tok in _IDENT.findall(text):
        last = tok.rsplit(".", 1)[-1]
        looks_like_code = (
            "_" in tok.strip("_")
            or "." in tok
            or any(c.isupper() for c in last[1:]) and any(c.islower() for c in last)
        )
        if looks_like_code and len(last) >= 3 and tok not in found:
            found.append(tok)
    return found


def _same_branch(rows: list[Any], branch_prefix: str | None) -> list[Any]:
    """Keep memories and the current branch's code rows, preserving rank order."""
    if not branch_prefix:
        return list(rows)
    return [r for r in rows if r["entity_type"] != "code" or r["entity_id"].startswith(branch_prefix)]


class HybridRetriever:
    """Combines exact symbol resolution, FTS5 BM25, BGE-M3 sparse, and sqlite-vec dense."""

    def __init__(
        self,
        db: CognoiaDB,
        embedder: EmbedderProtocol | None = None,
        *,
        strong_threshold: float = 0.025,
        weak_threshold: float = 0.012,
        colbert_promote_threshold: float = 0.65,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.strong_threshold = strong_threshold
        self.weak_threshold = weak_threshold
        self.colbert_promote_threshold = colbert_promote_threshold

    def _vectors_match(self) -> bool:
        """False when the stored vectors come from another backend or model (ADR-067): vectors
        from two spaces rank noise, so the search stays lexical until the next `cognoia index`
        re-encodes them. Checked per search, since a long-lived server outlives an index run."""
        mine = getattr(self.embedder, "vector_id", None)
        get_meta = getattr(self.db, "get_meta", None)
        if not mine or get_meta is None:
            return True
        # a database indexed before the meta existed holds FlagEmbedding vectors
        stored = get_meta("vec_model") or getattr(self.embedder, "legacy_vector_id", None)
        return stored is None or stored == mine

    def _build_hit(
        self,
        entity_type: str,
        entity_id: str,
        score: float,
        reason: str,
    ) -> SearchHit | None:
        if entity_type == "code":
            node = self.db.get_node(entity_id)
            if node is None:
                return None
            return SearchHit(
                entity_type="code",
                entity_id=entity_id,
                title=node["name"],
                summary=node["signature"] or node["file_path"],
                score=score,
                match_reason=reason,
                file_path=node["file_path"],
                start_line=node["start_line"],
                end_line=node["end_line"],
            )

        mem = self.db.get_memory(entity_id)
        if mem is None or mem.status == "superseded":
            return None
        return SearchHit(
            entity_type="memory",
            entity_id=entity_id,
            title=mem.title,
            summary=memory_summary(mem.body, 240),
            score=score,
            match_reason=reason,
            status=mem.status,
        )

    def search(
        self,
        query: str,
        *,
        branch: str | None = None,
        scope: str = "all",  # 'all' | 'code' | 'memory'
        limit: int = 6,
        rerank: bool = False,
        fast_prompt: bool = False,
    ) -> RetrievalResult:
        """Execute the 4-stage hybrid search pipeline."""
        clean_query = query.strip()
        profile = "fast_prompt" if fast_prompt else "full"
        if not clean_query:
            return RetrievalResult(confidence="MISS", hits=[], query_profile=profile)

        # Stage 1: Exact Symbol Resolution
        if scope in ("all", "code"):
            exact_rows = self.db.find_nodes_by_name(clean_query, branch=branch)
            if exact_rows:
                hits = [
                    SearchHit(
                        entity_type="code",
                        entity_id=row["id"],
                        title=row["name"],
                        summary=row["signature"] or row["file_path"],
                        score=1.0,
                        match_reason="exact_symbol",
                        file_path=row["file_path"],
                        start_line=row["start_line"],
                        end_line=row["end_line"],
                    )
                    for row in exact_rows[:limit]
                ]
                return RetrievalResult(
                    confidence="STRONG",
                    hits=hits,
                    query_profile=profile,
                )

        # Stage 2: Parallel Retrieval + RRF Fusion
        rrf_scores: dict[tuple[str, str], float] = {}
        reasons: dict[tuple[str, str], list[str]] = {}

        # Code nodes belong to one branch's graph (ids are `branch:path::symbol`); results
        # from other branches would point at code that is not checked out. Memories are
        # knowledge and stay visible on every branch. Candidate pools are oversized so
        # that filtering other branches out still leaves enough hits.
        branch_prefix = f"{branch}:" if branch else None
        pool = max(40, limit * 6)

        def _add_rank(entity_type: str, entity_id: str, rank: int, channel: str, weight: float = 1.0) -> None:
            if entity_type == "code" and branch_prefix and not entity_id.startswith(branch_prefix):
                return
            key = (entity_type, entity_id)
            rrf_scores[key] = rrf_scores.get(key, 0.0) + weight * (1.0 / (RRF_K + rank))
            reasons.setdefault(key, []).append(channel)

        # Channel 2a: FTS5 BM25
        entity_filter = None if scope == "all" else scope
        fts_rows = self.db.search_fts(clean_query, entity_type=entity_filter, limit=pool)
        for idx, row in enumerate(_same_branch(fts_rows, branch_prefix), start=1):
            _add_rank(row["entity_type"], row["entity_id"], idx, "fts5")

        # Channel 2b & 2c: BGE-M3 Sparse + Dense (when embedder available)
        if self.embedder is not None and self._vectors_match():
            include_dense = not fast_prompt and self.db.vec_loaded
            try:
                q_dense, q_sparse = self.embedder.encode_query(
                    clean_query,
                    include_dense=include_dense,
                    include_sparse=True,
                )
            except Exception as exc:  # noqa: BLE001 - model missing/OOM: fall back to FTS5 (ADR-038)
                log_error(getattr(self.db, "repo_root", None), "embedder:encode_query", exc)
                self.embedder = None
                q_dense, q_sparse = None, None

            if q_sparse and scope in ("all", "code"):
                sparse_hits = [
                    h
                    for h in self.db.search_sparse(q_sparse, entity_type="code", limit=pool)
                    if not branch_prefix or h[0].startswith(branch_prefix)
                ]
                for idx, (eid, etype, _dot) in enumerate(sparse_hits, start=1):
                    _add_rank(etype, eid, idx, "sparse")

            if include_dense and q_dense is not None:
                if scope in ("all", "code"):
                    dense_hits = [
                        h
                        for h in self.db.search_code_dense(q_dense, limit=pool)
                        if not branch_prefix or h[0].startswith(branch_prefix)
                    ]
                    for idx, (eid, _sim) in enumerate(dense_hits, start=1):
                        _add_rank("code", eid, idx, "dense")
                if scope in ("all", "memory"):
                    for idx, (mid, _sim) in enumerate(
                        self.db.search_memory_dense(q_dense, limit=pool), start=1
                    ):
                        _add_rank("memory", mid, idx, "dense")

        # Stage 2b: identifiers named inside a sentence ("como funciona gerar_chunks?").
        # Stage 1 only fires when the whole query is a name; agents usually mention the
        # symbol in passing. A named symbol of this branch goes to the top with a score that
        # clears the STRONG gate, while the rest of the question still ranks the other hits.
        if scope in ("all", "code"):
            for ident in extract_identifiers(clean_query):
                rows = self.db.find_nodes_by_name(ident, branch=branch)
                if not rows and "." in ident:  # `Class.method` / `module.func`: stored by short name
                    short = ident.rsplit(".", 1)[-1]
                    rows = [r for r in self.db.find_nodes_by_name(short, branch=branch) if r["id"].endswith(ident)]
                    rows = rows or self.db.find_nodes_by_name(short, branch=branch)
                for row in rows[:3]:
                    key = ("code", row["id"])
                    rrf_scores[key] = rrf_scores.get(key, 0.0) + self.strong_threshold
                    reasons.setdefault(key, []).append("named")

        if not rrf_scores:
            return RetrievalResult(confidence="MISS", hits=[], query_profile=profile)

        # Ordering prefers symbols over whole files and documentation sections: measured with
        # `cognoia eval` on this repo, docs written in the user's language crowded out the code
        # the agent needs (hybrid hit@6 67% -> 80%). Only the order changes; gating below still
        # uses the unweighted score, so prompt-recall injection behaves as before.
        code_ids = [eid for (etype, eid) in rrf_scores if etype == "code"]
        broad = self.db.node_ids_of_kinds(code_ids, BROAD_NODE_KINDS) if code_ids else set()
        # Test code too: descriptive test names (`test_bm25_...`) otherwise crowd the few
        # recall slots with tests instead of the code under discussion.
        broad |= {eid for eid in code_ids if _TEST_PATH.search(eid.split(":", 1)[-1].split("::", 1)[0])}

        def _order(kv: tuple[tuple[str, str], float]) -> float:
            (etype, eid), score = kv
            return score * (BROAD_NODE_WEIGHT if etype == "code" and eid in broad else 1.0)

        ranked = sorted(rrf_scores.items(), key=_order, reverse=True)
        cap = BROAD_HIT_CAP.get(scope)
        if cap is not None:
            kept, deferred, n_broad = [], [], 0
            for kv in ranked:
                is_broad = kv[0][0] == "code" and kv[0][1] in broad
                if is_broad and n_broad >= cap:
                    deferred.append(kv)
                    continue
                n_broad += is_broad
                kept.append(kv)
            ranked = kept + deferred
        hits: list[SearchHit] = []
        for (etype, eid), score in ranked:
            if len(hits) >= limit:
                break
            hit = self._build_hit(etype, eid, score, "+".join(reasons[(etype, eid)]))
            if hit is not None:
                hits.append(hit)

        if not hits:
            return RetrievalResult(confidence="MISS", hits=[], query_profile=profile)

        # Stage 3: Confidence Gating
        top_score = hits[0].score
        if top_score >= self.strong_threshold:
            confidence: ConfidenceLevel = "STRONG"
        elif top_score >= self.weak_threshold:
            confidence = "WEAK"
        else:
            confidence = "MISS"

        # Stage 4: ColBERT Late-Interaction Re-ranking on ambiguous WEAK pairs
        reranked = False
        if (
            rerank
            and not fast_prompt
            and confidence == "WEAK"
            and self.embedder is not None
            and len(hits) >= 2
            and (hits[0].score - hits[1].score) <= 0.006
        ):
            top_candidates = hits[:4]
            docs = [f"{h.title}\n{h.summary}" for h in top_candidates]
            cb_scores = self.embedder.rerank_colbert(clean_query, docs)
            if len(cb_scores) == len(top_candidates):
                paired = sorted(
                    zip(top_candidates, cb_scores, strict=True),
                    key=lambda item: item[1],
                    reverse=True,
                )
                hits = [
                    SearchHit(
                        entity_type=h.entity_type,
                        entity_id=h.entity_id,
                        title=h.title,
                        summary=h.summary,
                        score=cb,
                        match_reason=f"{h.match_reason}+colbert",
                        file_path=h.file_path,
                        start_line=h.start_line,
                        end_line=h.end_line,
                        status=h.status,
                    )
                    for h, cb in paired
                ] + hits[4:]
                reranked = True
                if hits[0].score >= self.colbert_promote_threshold:
                    confidence = "STRONG"

        return RetrievalResult(
            confidence=confidence,
            hits=hits,
            query_profile=profile,
            reranked=reranked,
        )

    def fast_prompt_recall(
        self,
        query: str,
        *,
        branch: str | None = None,
        limit: int = 3,
    ) -> RetrievalResult:
        """Low-latency recall profile for `UserPromptSubmit` hooks (FTS5 + sparse only)."""
        return self.search(
            query,
            branch=branch,
            scope="all",
            limit=limit,
            rerank=False,
            fast_prompt=True,
        )
