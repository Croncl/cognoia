"""Plain records and helpers shared by the storage mixins and their callers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime


def utc_now_iso() -> str:
    """Return the current UTC time as ISO 8601 string."""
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
    """Inputs describing a code node (function, class, method, file, table or document section)."""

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


@dataclass(slots=True)  # millions of edges on a large repository: no per-instance dict (ADR-071)
class CodeEdgeInput:
    """Inputs describing a code edge between two AST nodes."""

    src_id: str
    dst_id: str
    edge_type: str
    confidence: str = "EXTRACTED"
    source: str = "ast"


@dataclass
class MemoryRecord:
    """A persisted memory record representing a knowledge entry."""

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
    author: str | None = None  # agent that saved it (ADR-075); None = unknown
