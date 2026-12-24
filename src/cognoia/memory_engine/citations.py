"""Anchors that cite lines: `src/a.py:120` or `src/a.py:120-124` (ADR-095).

A memory about one line of a long function was flagged by every edit of that function. A cited
anchor is stored on the symbol that holds the lines, plus a hash of them; when the symbol's body
changes, the memory asks for review only if those lines are no longer in it. Line numbers are
never stored: the lines are searched for, so code added above them does not matter.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from pathlib import Path

from cognoia.storage.db import CognoiaDB

_CITED = re.compile(r"(?P<path>.+?):(?P<first>\d+)(?:-(?P<last>\d+))?")


def parse_cited(target: str) -> tuple[str, int, int] | None:
    """`src/a.py:120-124` -> (path, 120, 124); None for any other form of target."""
    m = _CITED.fullmatch(target)
    if m is None:
        return None
    first = int(m["first"])
    last = int(m["last"] or first)
    return (m["path"], first, last) if 1 <= first <= last else None


def read_lines(repo_root: Path, path: str) -> list[str] | None:
    try:
        # only "\n" ends a line, as in tree-sitter: str.splitlines also breaks on \f and others
        return (repo_root / path).read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return None


def _clean(lines: Sequence[str]) -> list[str]:
    """Spacing and blank lines do not count: reindenting code is not changing it."""
    return [c for line in lines if (c := " ".join(line.split()))]


def _digest(clean: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(clean).encode()).hexdigest()[:16]


def _count(clean: Sequence[str], cite: str) -> int:
    n = int(cite.split(":", 1)[0])
    return sum(_digest(clean[i:i + n]) == cite.split(":", 1)[1] for i in range(len(clean) - n + 1))


def make_cite(lines: Sequence[str], node: tuple[int, int], cited: tuple[int, int]) -> str | None:
    """`<number of lines>:<hash>` of the cited lines, or None when they are blank or repeated
    inside the symbol: a repeated line could change and still seem to be there."""
    picked = _clean(lines[cited[0] - 1 : cited[1]])
    if not picked:
        return None
    cite = f"{len(picked)}:{_digest(picked)}"
    return cite if _count(_clean(lines[node[0] - 1 : node[1]]), cite) == 1 else None


def flag_changed_body(db: CognoiaDB, node_id: str, start_line: int, end_line: int) -> list[str]:
    """Mark `needs_review` the memories on a symbol whose body changed, except those that cite
    lines still in it (`start_line`..`end_line` is where the symbol is now)."""
    cites = db.cites_on(node_id)
    held: set[str] = set()
    if any(cites.values()):
        path = node_id.split(":", 1)[1].partition("::")[0]
        lines = read_lines(db.repo_root, path)
        if lines is not None:
            body = _clean(lines[start_line - 1 : end_line])
            held = {
                mem_id for mem_id, cite in cites.items()
                if cite and all(_count(body, c) for c in cite.split())
            }
    return db.mark_memories_for_node(node_id, "needs_review", keep=held)
