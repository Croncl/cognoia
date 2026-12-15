"""Guided tour of a codebase, chosen from the graph alone (ADR-061).

A short ordered list of the symbols worth reading first, each with the reason it was picked:
  * entry points: nothing in the project calls them and they reach much of the code;
  * the center of each large community (symbols that work together), the most used one;
  * the most used symbols overall, and the most used SQL tables.
Steps are ordered by how far each one is from the entry points along calls, so the tour reads
from the outside in. Deterministic: the same graph gives the same tour, no LLM.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict, deque
from pathlib import Path, PurePosixPath
from typing import Any

from cognoia.ast_engine.architecture import module_summary
from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.roles import ROLE_LABEL, path_role
from cognoia.storage.db import CognoiaDB

TOUR_LIMIT = 12
_FLOW_EDGES = frozenset({"CALLS", "INHERITS", "IMPLEMENTS", "REFERENCES", "QUERIES", "CELL_USES"})
_SYMBOL_KINDS = frozenset({"function", "method", "class", "interface", "enum", "table"})
_ENTRY_NAMES = frozenset({"main", "cli", "app", "run", "serve", "server", "start", "handler", "create_app"})
_MAX_ENTRIES = 3
_WRAPPER_NAMES = frozenset({"wrapper", "inner", "decorator", "decorated", "wrapped", "closure", "callback", "cb"})
# Code around the project, not the project: left out of the tour.
_PERIPHERAL_DIRS = frozenset(
    {"examples", "example", "benchmarks", "benchmark", "benches", "bench", "demo", "demos", "fuzz", "scripts",
     "deps", "vendor", "third_party", "thirdparty", "external", "node_modules", "docs", "doc"}
)


def _peripheral(path: str) -> bool:
    return any(part in _PERIPHERAL_DIRS for part in PurePosixPath(path).parts[:-1])


def _importance(fan_in: int, uses: int) -> float:
    """Many dependents and some work of its own: a leaf helper used everywhere (`len`, `free`)
    says less about the project than a function that is both used and uses others."""
    return math.sqrt(fan_in) * math.log2(2 + min(uses, 30))
_REACH_DEPTH = 4


def _reach(start: str, out: dict[str, set[str]], depth: int = _REACH_DEPTH) -> dict[str, int]:
    seen = {start: 0}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        if seen[cur] >= depth:
            continue
        for nxt in out.get(cur, ()):
            if nxt not in seen:
                seen[nxt] = seen[cur] + 1
                queue.append(nxt)
    return seen


def build_tour(
    db: CognoiaDB, branch: str, repo_root: Path | None = None, *, limit: int = TOUR_LIMIT
) -> dict[str, Any]:
    """Ordered tour steps for `branch`, at most `limit`."""
    nodes = {
        r["id"]: r
        for r in db.get_all_nodes(branch)
        if r["kind"] in _SYMBOL_KINDS and not is_test_path(r["file_path"]) and not _peripheral(r["file_path"])
    }
    out: dict[str, set[str]] = defaultdict(set)
    callers: dict[str, set[str]] = defaultdict(set)
    for e in db.get_all_edges(branch):
        a, b = e["src_id"], e["dst_id"]
        if e["edge_type"] in _FLOW_EDGES and a in nodes and b in nodes and a != b:
            out[a].add(b)
            callers[b].add(a)
    fan_in = {n: len(callers.get(n, ())) for n in nodes}
    score = {n: _importance(fan_in[n], len(out.get(n, ()))) for n in nodes}
    if not nodes:
        return {"branch": branch, "steps": [], "total_symbols": 0}

    picked: dict[str, dict[str, Any]] = {}
    files_seen: set[str] = set()

    def pick(nid: str, why: str, reason: str) -> bool:
        path = nodes[nid]["file_path"]
        if nid in picked or len(picked) >= limit or path in files_seen:  # one step per file
            return False
        picked[nid] = {"why": why, "reason": reason}
        files_seen.add(path)
        return True

    def public(nid: str) -> bool:
        return not nodes[nid]["name"].startswith("_")

    # 1. Entry points: uncalled, reaching the most code. Conventional names and cli/api files first.
    entries = []
    for nid, r in nodes.items():
        if fan_in[nid] or len(out.get(nid, ())) < 2 or r["kind"] == "table":
            continue
        reach = len(_reach(nid, out)) - 1
        if r["name"].startswith("_") or r["name"].lower() in _WRAPPER_NAMES:
            continue
        conventional = r["name"].lower() in _ENTRY_NAMES or path_role(r["file_path"]) in ("cli", "api")
        entries.append((not conventional, -reach, r["file_path"], nid, reach))
    entries.sort()
    entry_ids: list[str] = []
    for *_, nid, reach in entries:
        if len(entry_ids) >= _MAX_ENTRIES or reach < 3:
            break
        why = f"Ponto de entrada: nada no projeto o chama, e a partir dele se chega a {reach} símbolos."
        if pick(nid, "entry", why):
            entry_ids.append(nid)

    # 2. The center of each large community, largest community first.
    communities: dict[int, list[str]] = defaultdict(list)
    for nid, r in nodes.items():
        if r["community_id"] is not None and r["kind"] != "table":
            communities[r["community_id"]].append(nid)
    by_size = sorted(communities.values(), key=lambda m: (-len(m), min(m)))
    community_slots = max(1, (limit - len(picked)) // 2)
    for members in by_size[:community_slots]:
        if len(members) < 4:
            break
        center = max(members, key=lambda n: (public(n), score[n], -len(n), n))
        if fan_in[center] < 2:
            continue
        folders = Counter(str(PurePosixPath(nodes[m]["file_path"]).parent) for m in members)
        where = folders.most_common(1)[0][0]
        pick(
            center,
            "community",
            f"Centro de um grupo de {len(members)} símbolos que trabalham juntos (a maioria em {where}/):"
            f" o que mais liga o grupo (usado por {fan_in[center]}, usa {len(out.get(center, ()))}).",
        )

    # 3. Most used tables, then most used symbols overall.
    tables = sorted((n for n in nodes if nodes[n]["kind"] == "table" and fan_in[n]), key=lambda n: (-fan_in[n], n))
    for nid in tables[:2]:
        pick(nid, "table", f"Tabela usada por {fan_in[nid]} trechos de código: mostra que dados o projeto guarda.")
    hubs = (n for n in nodes if fan_in[n] >= 2 and public(n) and nodes[n]["kind"] != "table")
    for nid in sorted(hubs, key=lambda n: (-score[n], n)):  # score also weighs fan-out: filter, not break
        if len(picked) >= limit:
            break
        pick(nid, "hub", f"Muito usado: {fan_in[nid]} símbolos dependem dele. Entender este ajuda a ler o resto.")

    # Order: entry points, then by distance from the nearest entry point, then by use.
    dist: dict[str, int] = {}
    for e in entry_ids:
        for nid, d in _reach(e, out, depth=12).items():
            dist[nid] = min(d, dist.get(nid, d))
    unreached = 99
    order = sorted(picked, key=lambda n: (dist.get(n, unreached), -fan_in[n], n))

    summaries: dict[str, str | None] = {}
    steps = []
    for i, nid in enumerate(order, 1):
        r = nodes[nid]
        path = r["file_path"]
        if repo_root is not None and path not in summaries:
            target = repo_root / path
            summaries[path] = module_summary(target) if target.is_file() else None
        role = path_role(path)
        leads = sorted((n for n in out.get(nid, ()) if n in picked and n != nid), key=order.index)
        steps.append(
            {
                "step": i,
                "id": nid,
                "name": r["name"],
                "kind": r["kind"],
                "file_path": path,
                "start_line": r["start_line"],
                "signature": r["signature"],
                "why": picked[nid]["why"],
                "reason": picked[nid]["reason"],
                "role": role,
                "role_label": ROLE_LABEL[role],
                "file_summary": summaries.get(path),
                "used_by": fan_in[nid],
                "uses": len(out.get(nid, ())),
                "leads_to": leads[:4],
            }
        )
    return {"branch": branch, "steps": steps, "total_symbols": len(nodes)}
