"""Diff impact: which symbols a change touches, and which symbols depend on them (ADR-059).

The changed lines come from git (working tree against a base, HEAD by default, untracked files
included). A symbol is *changed* when one of its lines changed; a symbol is *impacted* when it
reaches a changed one through the graph (it calls it, imports its file, inherits from it, reads
its table), up to `max_depth` steps away. Deterministic: no LLM, only the stored graph.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import pygit2

from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.git_bridge.diff import open_repository
from cognoia.storage.db import CognoiaDB

# Edges along which a change spreads to the source of the edge.
IMPACT_EDGE_TYPES = frozenset({"CALLS", "IMPORTS", "INHERITS", "IMPLEMENTS", "REFERENCES", "QUERIES", "CELL_USES"})
MAX_DEPTH = 3
_MAX_LISTED = 300

_UNTRACKED = (
    pygit2.GIT_DIFF_INCLUDE_UNTRACKED
    | pygit2.GIT_DIFF_RECURSE_UNTRACKED_DIRS
    | pygit2.GIT_DIFF_SHOW_UNTRACKED_CONTENT
)


def changed_lines(repo_root: Path, base: str = "HEAD") -> dict[str, list[tuple[int, int]] | None] | None:
    """Path (relative to `repo_root`) -> changed line ranges in the new file; None for a file that
    is new as a whole or was deleted. None when there is no git repository or `base` is unknown."""
    repo = open_repository(repo_root)
    if repo is None or repo.head_is_unborn:
        return None
    try:
        tree = repo.revparse_single(base).peel(pygit2.Commit).tree
    except (KeyError, ValueError, pygit2.GitError):
        return None
    workdir = Path(repo.workdir).resolve()
    try:
        prefix = repo_root.resolve().relative_to(workdir).as_posix()
    except ValueError:
        return None
    prefix = "" if prefix == "." else prefix + "/"
    out: dict[str, list[tuple[int, int]] | None] = {}
    for patch in tree.diff_to_workdir(_UNTRACKED, context_lines=0):
        delta = patch.delta
        path = delta.new_file.path or delta.old_file.path
        if (prefix and not path.startswith(prefix)) or path.endswith("/"):  # "x/": a nested repository
            continue
        rel = path[len(prefix) :]
        if delta.status in (pygit2.GIT_DELTA_ADDED, pygit2.GIT_DELTA_UNTRACKED, pygit2.GIT_DELTA_DELETED):
            out[rel] = None
            continue
        ranges = []
        for h in patch.hunks:
            # a pure deletion has new_lines == 0: the line it sat next to counts as changed
            ranges.append((h.new_start, h.new_start + max(h.new_lines, 1) - 1))
        if ranges:
            out[rel] = ranges
    return out


def _overlaps(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= end and start <= b for a, b in ranges)


def diff_impact(
    db: CognoiaDB, branch: str, repo_root: Path, base: str = "HEAD", max_depth: int = MAX_DEPTH
) -> dict[str, Any]:
    """Changed symbols and the symbols that depend on them, nearest first."""
    lines = changed_lines(repo_root, base)
    if lines is None:
        return {"available": False, "base": base, "reason": "sem repositório git ou base desconhecida"}
    nodes = {r["id"]: r for r in db.get_all_nodes(branch)}
    by_file: dict[str, list[Any]] = {}
    for r in nodes.values():
        by_file.setdefault(r["file_path"], []).append(r)

    changed: list[str] = []
    for path, ranges in lines.items():
        for r in by_file.get(path, []):
            if r["kind"] == "file":
                if ranges is None:
                    changed.append(r["id"])
                continue
            if ranges is None or _overlaps(r["start_line"] or 0, r["end_line"] or 0, ranges):
                changed.append(r["id"])

    callers: dict[str, list[tuple[str, str]]] = {}
    for e in db.get_all_edges(branch):
        if e["edge_type"] in IMPACT_EDGE_TYPES:
            callers.setdefault(e["dst_id"], []).append((e["src_id"], e["edge_type"]))

    depth: dict[str, int] = dict.fromkeys(changed, 0)
    via: dict[str, tuple[str, str]] = {}
    queue = deque(changed)
    while queue:
        cur = queue.popleft()
        if depth[cur] >= max_depth:
            continue
        for src, etype in callers.get(cur, []):
            if src not in depth and src in nodes:
                depth[src] = depth[cur] + 1
                via[src] = (cur, etype)
                queue.append(src)

    def entry(nid: str) -> dict[str, Any]:
        r = nodes[nid]
        item = {
            "id": nid, "name": r["name"], "kind": r["kind"], "file_path": r["file_path"],
            "start_line": r["start_line"], "depth": depth[nid], "test": is_test_path(r["file_path"]),
        }
        if nid in via:
            item["via"], item["edge_type"] = via[nid]
        return item

    impacted = sorted((n for n in depth if depth[n] > 0), key=lambda n: (depth[n], nodes[n]["file_path"], n))
    changed_entries = [entry(n) for n in sorted(changed, key=lambda n: (nodes[n]["file_path"], n))]
    impacted_entries = [entry(n) for n in impacted]
    # Per file, uncapped: the architecture diagram paints every box, even past _MAX_LISTED.
    per_file: dict[str, dict[str, int]] = {}
    for nid, d in depth.items():
        f = per_file.setdefault(nodes[nid]["file_path"], {"changed": 0, "impacted": 0, "min_depth": d})
        f["changed" if d == 0 else "impacted"] += 1
        f["min_depth"] = min(f["min_depth"], d)
    return {
        "available": True,
        "base": base,
        "files": sorted(lines),
        "unindexed_files": sorted(p for p in lines if p not in by_file),
        "changed": changed_entries[:_MAX_LISTED],
        "impacted": impacted_entries[:_MAX_LISTED],
        "per_file": per_file,
        "counts": {
            "files": len(lines),
            "changed": len(changed_entries),
            "impacted": len(impacted_entries),
            "tests": sum(1 for i in impacted_entries if i["test"]),
            "by_depth": {d: sum(1 for i in impacted_entries if i["depth"] == d) for d in range(1, max_depth + 1)},
        },
    }
