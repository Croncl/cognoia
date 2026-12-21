"""Retrieval evaluation: does the right symbol or memory come back, and how high?

An eval set is a JSONL file (`.cognoia/eval.jsonl`, committed so the whole team measures the
same thing). Each line is a question with what counts as a correct answer:

    {"query": "evitar duas indexações ao mesmo tempo", "expect": ["hooks.py::_hook_snippet"], "scope": "code"}

A result is relevant when its id or title contains any `expect` string (case-insensitive), so
cases survive branch names and line shifts. Metrics per retrieval mode:

* hit@1 / hit@3 / hit@k: share of questions with a relevant result in the top 1 / 3 / k;
* MRR: mean of 1/rank of the first relevant result (0 when absent);
* avg ms: search latency.

Modes: `fts` (lexical only), `hybrid` (FTS5 + BGE-M3 sparse/dense), `rerank` (hybrid plus
ColBERT re-ranking of ambiguous results). Comparing them tells whether vectors or reranking
pay off for this project, and how many results per query are really needed.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cognoia.memory_engine.retriever import HybridRetriever

MODES = ("fts", "hybrid", "rerank")


@dataclass
class EvalCase:
    """A single evaluation case: a query and its expected answer patterns."""

    query: str
    expect: list[str]
    scope: str = "all"


@dataclass
class ModeResult:
    """Evaluation results for a retrieval mode: hit@1/3/k, MRR, avg latency and failed queries."""

    mode: str
    cases: int = 0
    hit1: float = 0.0
    hit3: float = 0.0
    hitk: float = 0.0
    mrr: float = 0.0
    avg_ms: float = 0.0
    misses: list[str] = field(default_factory=list)


def eval_path(repo_root: Path) -> Path:
    """Return the path to the evaluation JSONL file in .cognoia/eval.jsonl."""
    from cognoia.config import cognoia_dir

    return cognoia_dir(repo_root) / "eval.jsonl"


def load_cases(path: Path) -> list[EvalCase]:
    """Load evaluation cases from a JSONL file, skipping blank lines and comments.
    
    Args:
        path: The JSONL file to read
        
    Returns:
        List of EvalCase objects
        
    Raises:
        ValueError: When a case lacks 'query' or 'expect' fields
    """
    cases: list[EvalCase] = []
    if not path.exists():
        return cases
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        raw = json.loads(line)
        expect = raw.get("expect") or []
        if isinstance(expect, str):
            expect = [expect]
        if not raw.get("query") or not expect:
            raise ValueError(f"{path}:{n}: each case needs 'query' and 'expect'")
        cases.append(EvalCase(query=raw["query"], expect=list(expect), scope=raw.get("scope", "all")))
    return cases


def add_case(path: Path, case: EvalCase) -> None:
    """Append a new evaluation case to the JSONL file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"query": case.query, "expect": case.expect, "scope": case.scope}, ensure_ascii=False) + "\n")


def _first_relevant_rank(hits: list[Any], expect: list[str]) -> int | None:
    needles = [e.lower() for e in expect]
    for rank, h in enumerate(hits, start=1):
        hay = f"{h.entity_id} {h.title}".lower()
        if any(n in hay for n in needles):
            return rank
    return None


def run_eval(
    db: Any,
    cases: list[EvalCase],
    *,
    branch: str,
    embedder: Any | None,
    modes: tuple[str, ...] = MODES,
    limit: int = 6,
) -> list[ModeResult]:
    """Run every case under each mode. Vector modes are skipped without an embedder."""
    results: list[ModeResult] = []
    for mode in modes:
        if mode not in MODES:
            raise ValueError(f"Unknown mode '{mode}'. Choose from: {', '.join(MODES)}")
        if mode != "fts" and embedder is None:
            continue
        retriever = HybridRetriever(db, embedder=None if mode == "fts" else embedder)
        res = ModeResult(mode=mode, cases=len(cases))
        rr_sum, total_ms = 0.0, 0.0
        for case in cases:
            started = time.perf_counter()
            out = retriever.search(
                case.query, branch=branch, scope=case.scope, limit=limit, rerank=(mode == "rerank")
            )
            total_ms += (time.perf_counter() - started) * 1000
            rank = _first_relevant_rank(out.hits[:limit], case.expect)
            if rank is None:
                res.misses.append(case.query)
                continue
            rr_sum += 1.0 / rank
            res.hit1 += rank <= 1
            res.hit3 += rank <= 3
            res.hitk += 1
        if cases:
            n = len(cases)
            res.hit1, res.hit3, res.hitk = res.hit1 / n, res.hit3 / n, res.hitk / n
            res.mrr = rr_sum / n
            res.avg_ms = total_ms / n
        results.append(res)
    return results
