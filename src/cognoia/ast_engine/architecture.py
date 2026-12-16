"""Architecture map: symbols collapsed into files, files grouped by folder, laid out in layers.

The symbol graph answers "who calls this function"; this view answers "how is the project
organised". Every symbol edge becomes a weighted edge between the files (or, in a large repo,
the folders) that hold its two ends. Folders and files are ranked so that callers sit above
what they call; edges that close a cycle between two modules are flagged.

Deterministic and local: no LLM, no network. Labels come from file names and module docstrings.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

import networkx as nx
import pathspec

from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.roles import ROLE_LABEL, ROLE_ORDER, path_role
from cognoia.config import load_config
from cognoia.storage.db import CognoiaDB

# Relations that say "this module depends on that one". DOCUMENTS links docs to code, not code
# to code, so it is left out.
ARCH_EDGE_TYPES = frozenset({"CALLS", "IMPORTS", "INHERITS", "IMPLEMENTS", "REFERENCES", "QUERIES", "CELL_USES"})
_SHOWN_FILE_KINDS = frozenset({"code", "schema", "notebook"})

# Above this many files, modules become folders: a browser can lay out ~80 boxes legibly.
MAX_MODULES = 80
MAX_EDGES = 600
_TOP_SYMBOLS = 3
_SUMMARY_CHARS = 90
_SUMMARY_READ_BYTES = 8192

_PY_DOCSTRING = re.compile(r'^\s*(?:#[^\n]*\n\s*)*[rRuUbB]{0,2}("""|\'\'\')(.*?)\1', re.DOTALL)
_COMMENT_LINE = re.compile(r"^\s*(?://+|#+|--+|/\*+|\*+|;+)\s?(.*?)\s*(?:\*/)?\s*$")
_NOISE = re.compile(
    r"^(!|-\*-|copyright|\(c\)|license|spdx|eslint|@ts-|prettier|use strict|nolint|type: ignore|pragma)",
    re.IGNORECASE,
)


def _first_sentence(text: str) -> str | None:
    lines = [ln.strip() for ln in text.strip().splitlines()]
    para: list[str] = []
    for ln in lines:
        if not ln:
            if para:
                break
            continue
        para.append(ln)
    sentence = " ".join(para)
    if not sentence:
        return None
    cut = re.search(r"(?<=[.!?])\s", sentence)
    if cut:
        sentence = sentence[: cut.start()]
    sentence = sentence.rstrip(".")
    if len(sentence) > _SUMMARY_CHARS:
        sentence = sentence[: _SUMMARY_CHARS - 1].rstrip() + "…"
    return sentence


def module_summary(path: Path) -> str | None:
    """First sentence of a file's module docstring or leading comment, or None."""
    try:
        with path.open("rb") as fh:
            head = fh.read(_SUMMARY_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None
    if path.suffix in (".py", ".pyi"):
        m = _PY_DOCSTRING.match(head)
        return _first_sentence(m.group(2)) if m else None
    comment: list[str] = []
    for ln in head.splitlines():
        if not ln.strip():
            if comment:
                break
            continue
        m = _COMMENT_LINE.match(ln)
        if not m:
            break
        text = m.group(1).strip()
        if not text or _NOISE.match(text):
            if comment:
                break
            continue
        comment.append(text)
    return _first_sentence("\n".join(comment)) if comment else None


def _parent(path: str) -> str:
    parent = str(PurePosixPath(path).parent)
    return "." if parent in ("", ".") else parent


def _folder_key(path: str, depth: int) -> str:
    parts = PurePosixPath(path).parts[:-1]
    return "/".join(parts[:depth]) or "."


def _choose_module_keys(paths: list[str], max_modules: int, scope: str = "") -> tuple[str, dict[str, str]]:
    """Map each file to its module: the file itself, or the deepest folder level that fits.

    Inside an open folder (`scope`), the files sitting directly in it stay files and only the
    subfolders are collapsed: otherwise they would fold into one box equal to the folder itself.
    """
    if len(paths) <= max_modules:
        return "file", {p: p for p in paths}
    min_depth = len(PurePosixPath(scope).parts) + 1 if scope else 1
    loose = [p for p in paths if scope and len(PurePosixPath(p).parts) == min_depth]
    nested = [p for p in paths if not (scope and len(PurePosixPath(p).parts) == min_depth)]
    budget = max(max_modules - len(loose), 1)
    mapping = {p: p for p in loose}
    max_depth = max((len(PurePosixPath(p).parts) - 1 for p in nested), default=min_depth)
    for depth in range(max_depth, min_depth - 1, -1):
        keys = {p: _folder_key(p, depth) for p in nested}
        if len(set(keys.values())) <= budget:
            break
    else:
        keys = {p: _folder_key(p, min_depth) for p in nested}
    mapping.update(keys)
    if not nested:
        return "file", mapping
    return ("mixed" if loose else "folder"), mapping


def _norm_scope(scope: str) -> str:
    return scope.strip().strip("/") if scope.strip() not in ("", ".", "/") else ""


def _in_module(path: str, module: str) -> bool:
    return module in ("", ".") or path == module or path.startswith(module.rstrip("/") + "/")


def _module_map(
    db: CognoiaDB, branch: str, scope: str, include_tests: bool, max_modules: int
) -> tuple[str, dict[str, str], set[str]]:
    """(level, file -> module, every shown file of the project) for one view of the diagram."""
    files = db.get_files_map(branch)
    project = {
        p for p, row in files.items() if row["kind"] in _SHOWN_FILE_KINDS and (include_tests or not is_test_path(p))
    }
    eligible = sorted(p for p in project if _in_module(p, scope))
    level, module_of_file = _choose_module_keys(eligible, max_modules, scope)
    return level, module_of_file, project


def _layers(nodes: list[str], edges: dict[tuple[str, str], int]) -> tuple[dict[str, int], set[tuple[str, str]]]:
    """Longest-path layering: callers get lower ranks than what they call.

    Cycles are broken by dropping, inside each strongly connected component, its lightest
    edge until none is left: the heavy direction sets the flow (`cli -> db` with 29 calls
    wins over `db -> config` with 1). The dropped edges are returned as `upward`: they run
    against the flow and are drawn going up. Nodes with no edge at all go to a last layer.
    """
    graph = nx.DiGraph()
    graph.add_nodes_from(nodes)
    for (a, b), w in edges.items():
        graph.add_edge(a, b, weight=w)
    upward: set[tuple[str, str]] = set()
    while True:
        tangled = [c for c in nx.strongly_connected_components(graph) if len(c) > 1]
        if not tangled:
            break
        for comp in tangled:
            sub = graph.subgraph(comp)
            a, b, _ = min(sub.edges(data="weight"), key=lambda e: (e[2], e[0], e[1]))
            graph.remove_edge(a, b)
            upward.add((a, b))
    ranks: dict[str, int] = {}
    for n in nx.topological_sort(graph):
        ranks[n] = max((ranks[p] + 1 for p in graph.predecessors(n)), default=0)
    linked = {n for pair in edges for n in pair}
    last = max((r for n, r in ranks.items() if n in linked), default=-1) + 1
    for n in nodes:
        if n not in linked:
            ranks[n] = last
    return ranks, upward


def _cycle_edges(edges: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Edges inside a strongly connected component: real dependency cycles."""
    graph = nx.DiGraph(list(edges))
    member: dict[str, int] = {}
    for i, comp in enumerate(nx.strongly_connected_components(graph)):
        for n in comp:
            member[n] = i
    return {(a, b) for (a, b) in edges if member[a] == member[b]}


def _edge_class(slot: dict[str, Any]) -> str:
    """`code` when the parser saw at least one of the links, `sql` for table use found in
    strings, `inferred` for the rest (calls resolved by name only)."""
    if slot["extracted"]:
        return "code"
    if set(slot["types"]) <= {"QUERIES", "REFERENCES"}:
        return "sql"
    return "inferred"


def _order(ranks: dict[str, int], edges: dict[tuple[str, str], int], weight_of: dict[str, int]) -> dict[str, int]:
    """Position inside each rank, by the barycenter heuristic (fewer crossings), two sweeps."""
    by_rank: dict[int, list[str]] = defaultdict(list)
    for n, r in ranks.items():
        by_rank[r].append(n)
    for members in by_rank.values():
        members.sort(key=lambda n: (-weight_of.get(n, 0), n))
    preds: dict[str, list[tuple[str, int]]] = defaultdict(list)
    succs: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for (a, b), w in edges.items():
        if ranks[a] != ranks[b]:
            succs[a].append((b, w))
            preds[b].append((a, w))

    def sweep(rank_seq: list[int], neigh: dict[str, list[tuple[str, int]]]) -> None:
        pos = {n: i for members in by_rank.values() for i, n in enumerate(members)}
        for r in rank_seq:
            members = by_rank[r]

            def bary(n: str) -> float:
                linked = neigh.get(n) or []
                total = sum(w for _, w in linked)
                if not total:
                    return float(pos[n])  # unlinked: keep its place
                return sum(pos[m] * w for m, w in linked) / total

            members.sort(key=bary)
            for i, n in enumerate(members):
                pos[n] = i

    ordered = sorted(by_rank)
    for _ in range(2):
        sweep(ordered[1:], preds)
        sweep(list(reversed(ordered[:-1])), succs)
    return {n: i for members in by_rank.values() for i, n in enumerate(members)}


def _segments(
    folder_members: dict[str, list[str]], rank_of: dict[str, int], folder_top: dict[str, int]
) -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    """Split a folder whose modules sit far apart in the layering into stacked parts.

    A break goes between two consecutive layers of the folder that are at least two apart and
    have another folder starting in between, so the entry point and the shared leaves of one
    package are drawn at their own heights. Returns module -> part id, part id -> folder path
    and part id -> part number (1 for the first).
    """
    group_of: dict[str, str] = {}
    group_path: dict[str, str] = {}
    group_part: dict[str, int] = {}
    for folder, members in folder_members.items():
        others = [top for f, top in folder_top.items() if f != folder]
        part, prev = 1, None
        for m in sorted(members, key=lambda m: (rank_of[m], m)):
            r = rank_of[m]
            if prev is not None and r - prev >= 2 and any(prev < top <= r for top in others):
                part += 1
            prev = r
            gid = folder if part == 1 else f"{folder}#{part}"
            group_of[m] = gid
            group_path[gid] = folder
            group_part[gid] = part
    return group_of, group_path, group_part


def _group_labels(groups: list[str]) -> dict[str, str]:
    """Shortest readable label: the fewest trailing folder names that tell groups apart.

    `src/cognoia/viewer` and `src/cognoia/viewer/static` become `viewer` and `static`; two
    `checks` folders keep one more level each. The full path stays in the group's `path`.
    """
    labels: dict[str, str] = {}
    split = {g: PurePosixPath(g).parts if g != "." else () for g in groups}
    for g, parts in split.items():
        if not parts:
            labels[g] = "(raiz)"
            continue
        for n in range(1, len(parts) + 1):
            tail = parts[-n:]
            if all(other == g or other_parts[-n:] != tail for other, other_parts in split.items()):
                break
        labels[g] = "/".join(tail)
    return labels


def _assign_layers(modules: list[str], kind_of: dict[str, str], layers: list[list[str]]) -> dict[str, int]:
    """Module -> index of the first configured layer matching it (folders match as `dir/`)."""
    if not layers:
        return {}
    specs = [pathspec.PathSpec.from_lines("gitignore", patterns) for patterns in layers]
    out: dict[str, int] = {}
    for m in modules:
        probe = m if kind_of[m] == "file" else m.rstrip("/") + "/"
        for i, spec in enumerate(specs):
            if spec.match_file(probe):
                out[m] = i
                break
    return out


# Stable = many dependents and few dependencies (I = uses / (uses + used by), Martin's
# instability). A stable module that depends on an unstable one inherits its churn.
_STABLE_MAX_I = 0.3
_UNSTABLE_MIN_I = 0.7
_STABLE_MIN_FAN_IN = 3
_LARGE_MIN_SYMBOLS = 40
_LARGE_MIN_LINKS = 8


def _diagnostics(
    modules: list[str],
    weights: dict[tuple[str, str], int],
    edge_class: dict[tuple[str, str], str],
    module_cycle: set[tuple[str, str]],
    upward: set[tuple[str, str]],
    violations: set[tuple[str, str]],
    layer_of: dict[str, int],
    symbols: Counter[str],
    fan_in: Counter[str],
    fan_out: Counter[str],
    instability: dict[str, float | None],
) -> dict[str, Any]:
    cycle_graph = nx.DiGraph(list(module_cycle))
    cycles = []
    for comp in nx.strongly_connected_components(cycle_graph):
        if len(comp) < 2:
            continue
        cut = sorted(
            ({"src": a, "dst": b, "weight": weights[(a, b)]} for (a, b) in upward if a in comp and b in comp),
            key=lambda e: e["weight"],
        )
        cycles.append({"modules": sorted(comp), "cut": cut})
    cycles.sort(key=lambda c: -len(c["modules"]))

    unstable_deps = []
    for (a, b), w in weights.items():
        ia, ib = instability[a], instability[b]
        if edge_class[(a, b)] != "code" or ia is None or ib is None:
            continue
        if fan_in[b] <= 1:  # used only by `a`: a private part of it (a mixin, a helper split off)
            continue
        if ia <= _STABLE_MAX_I and fan_in[a] >= _STABLE_MIN_FAN_IN and ib >= _UNSTABLE_MIN_I:
            unstable_deps.append({"src": a, "dst": b, "weight": w, "src_instability": ia, "dst_instability": ib})
    unstable_deps.sort(key=lambda e: (e["src_instability"] - e["dst_instability"], -e["weight"]))

    sizes = sorted(symbols[m] for m in modules)
    median = sizes[len(sizes) // 2] if sizes else 0
    large = [
        {"module": m, "symbols": symbols[m], "fan_in": fan_in[m], "fan_out": fan_out[m]}
        for m in modules
        if symbols[m] >= max(_LARGE_MIN_SYMBOLS, 3 * median) and fan_in[m] + fan_out[m] >= _LARGE_MIN_LINKS
    ]
    large.sort(key=lambda x: -x["symbols"])

    def top(counter: Counter[str], minimum: int) -> list[dict[str, Any]]:
        return [{"module": m, "count": n} for m, n in counter.most_common(5) if n >= minimum]

    return {
        "cycles": cycles,
        "layer_violations": sorted(
            (
                {"src": a, "dst": b, "weight": weights[(a, b)], "src_layer": layer_of[a], "dst_layer": layer_of[b]}
                for (a, b) in violations
            ),
            key=lambda e: -e["weight"],
        ),
        "unstable_dependencies": unstable_deps[:10],
        "large_modules": large[:5],
        "most_used": top(fan_in, 6),
        "most_dependent": top(fan_out, 8),
        "unlayered": sorted(m for m in modules if layer_of and m not in layer_of)[:20],
    }


def build_architecture(
    db: CognoiaDB,
    branch: str,
    repo_root: Path | None = None,
    *,
    include_tests: bool = False,
    max_modules: int = MAX_MODULES,
    layers: list[list[str]] | None = None,
    scope: str = "",
) -> dict[str, Any]:
    """Module-level map of the project for `branch`, or of one folder of it (`scope`).

    Returns groups (folders), modules (files, or folders in a large repo) and weighted edges
    between modules, with a layer `rank` and an `order` inside each layer for drawing.
    `repo_root` enables summaries read from module docstrings on disk and, when `layers` is
    not given, the layers of `.cognoia/config.toml`. `diagnostics` lists cycles, layer
    violations, stable modules that depend on unstable ones and oversized modules.

    With `scope` (a folder), only its files are drawn, split into subfolders when there are too
    many; links that leave or enter the folder are counted per module as `ext_out` / `ext_in`.
    This is how a large repository is explored: whole project by folders, then one folder deeper.
    """
    if layers is None:
        layers = load_config(repo_root).layers if repo_root is not None else []
    scope = _norm_scope(scope)
    level, module_of_file, project = _module_map(db, branch, scope, include_tests, max_modules)

    node_file: dict[str, str] = {}
    node_name: dict[str, str] = {}
    node_kind: dict[str, str] = {}
    symbols: Counter[str] = Counter()
    for row in db.get_all_nodes(branch):
        node_file[row["id"]] = row["file_path"]
        node_name[row["id"]] = row["name"]
        node_kind[row["id"]] = row["kind"]
        if row["kind"] != "file" and row["file_path"] in module_of_file:
            symbols[module_of_file[row["file_path"]]] += 1

    agg: dict[tuple[str, str], dict[str, Any]] = {}
    ext_in: Counter[str] = Counter()
    ext_out: Counter[str] = Counter()
    for edge in db.get_all_edges(branch):
        if edge["edge_type"] not in ARCH_EDGE_TYPES:
            continue
        src_file, dst_file = node_file.get(edge["src_id"], ""), node_file.get(edge["dst_id"], "")
        src = module_of_file.get(src_file)
        dst = module_of_file.get(dst_file)
        if scope and (src is None) != (dst is None):
            if src is not None and dst_file in project:
                ext_out[src] += 1
            elif dst is not None and src_file in project:
                ext_in[dst] += 1
            continue
        if src is None or dst is None or src == dst:
            continue
        slot = agg.setdefault(
            (src, dst), {"weight": 0, "types": Counter(), "extracted": 0, "targets": Counter()}
        )
        slot["weight"] += 1
        slot["types"][edge["edge_type"]] += 1
        if edge["confidence"] == "EXTRACTED":
            slot["extracted"] += 1
        if node_kind.get(edge["dst_id"]) != "file":
            slot["targets"][node_name.get(edge["dst_id"], "")] += 1

    # Files without symbols (empty `__init__.py`, plain HTML) only re-export or hold markup:
    # boxes for them would be noise.
    modules = sorted({m for m in module_of_file.values() if symbols[m]})
    shown = set(modules)
    hidden = len(set(module_of_file.values())) - len(modules)
    agg = {pair: slot for pair, slot in agg.items() if pair[0] in shown and pair[1] in shown}
    files_in: Counter[str] = Counter(module_of_file.values())
    edge_class = {pair: _edge_class(slot) for pair, slot in agg.items()}

    # Layout and cycles trust what the parser saw; SQL table use is directional (code -> schema)
    # so it can place schema files without inventing cycles. Name-only guesses are left out.
    weights = {pair: slot["weight"] for pair, slot in agg.items() if edge_class[pair] != "inferred"}
    module_cycle = _cycle_edges({pair for pair in weights if edge_class[pair] == "code"})

    # Layers are computed per module over the whole project, then each folder sits at the layer
    # of its highest module. Ranking folders directly fails on a top-level package that holds
    # both the entry point (cli.py) and shared leaves (config.py): it lands in the middle.
    module_weight: Counter[str] = Counter()
    for (a, b), w in weights.items():
        module_weight[a] += w
        module_weight[b] += w
    global_rank, upward = _layers(modules, weights)
    global_pos = _order(global_rank, weights, module_weight)
    linked = {m for pair in weights for m in pair}
    isolated_layer = max(global_rank.values(), default=0) + 1
    rank_of = {m: global_rank[m] if m in linked else isolated_layer for m in modules}

    folder_members: dict[str, list[str]] = defaultdict(list)
    for m in modules:
        folder_members[_parent(m)].append(m)
    folder_top = {f: min(rank_of[m] for m in ms) for f, ms in folder_members.items()}
    group_of, group_path, group_part = _segments(folder_members, rank_of, folder_top)
    groups = sorted(group_path)
    members_of: dict[str, list[str]] = defaultdict(list)
    for m in modules:
        members_of[group_of[m]].append(m)

    raw_group_rank = {g: min(rank_of[m] for m in members) for g, members in members_of.items()}
    band_of = {r: i for i, r in enumerate(sorted(set(raw_group_rank.values())))}
    group_rank = {g: band_of[r] for g, r in raw_group_rank.items()}
    group_edges: dict[tuple[str, str], int] = defaultdict(int)
    for (a, b), w in weights.items():
        ga, gb = group_of[a], group_of[b]
        if ga != gb:
            group_edges[(ga, gb)] += w
    group_weight: Counter[str] = Counter()
    for (a, b), w in group_edges.items():
        group_weight[a] += w
        group_weight[b] += w
    group_order = _order(group_rank, group_edges, group_weight)

    module_rank: dict[str, int] = {}
    module_order: dict[str, int] = {}
    for members in members_of.values():
        rows = {r: i for i, r in enumerate(sorted({rank_of[m] for m in members}))}
        by_row: dict[int, list[str]] = defaultdict(list)
        for m in members:
            module_rank[m] = rows[rank_of[m]]
            by_row[module_rank[m]].append(m)
        for row in by_row.values():
            for i, m in enumerate(sorted(row, key=lambda m: (global_pos[m], m))):
                module_order[m] = i

    fan_in: Counter[str] = Counter(b for (_, b) in weights)
    fan_out: Counter[str] = Counter(a for (a, _) in weights)
    instability = {
        m: round(fan_out[m] / (fan_in[m] + fan_out[m]), 2) if fan_in[m] + fan_out[m] else None for m in modules
    }
    kind_of = {m: "file" if level == "file" or m in module_of_file else "folder" for m in modules}
    layer_of = _assign_layers(modules, kind_of, layers)
    # Descriptive only: roles by path rules are too rough to flag "wrong direction" links (ADR-060).
    role_of = {m: path_role(m, is_folder=kind_of[m] == "folder") for m in modules}
    violations = {
        (a, b)
        for (a, b) in weights
        if edge_class[(a, b)] == "code"
        and layer_of.get(a) is not None
        and layer_of.get(b) is not None
        and layer_of[b] < layer_of[a]
    }

    def summary_for(key: str, kind: str) -> str | None:
        if repo_root is None:
            return None
        target = repo_root / key if kind == "file" else repo_root / key / "__init__.py"
        return module_summary(target) if target.is_file() else None

    labels = _group_labels(sorted(folder_members))
    out_groups = [
        {
            "id": g,
            "label": labels[group_path[g]],
            "path": group_path[g],
            "part": group_part[g],
            "rank": group_rank[g],
            "order": group_order[g],
            "summary": summary_for(group_path[g], "folder") if group_path[g] != "." and group_part[g] == 1 else None,
            "modules": len(members_of[g]),
            "role": Counter(role_of[m] for m in members_of[g]).most_common(1)[0][0],
        }
        for g in groups
    ]
    out_modules = [
        {
            "id": m,
            "label": PurePosixPath(m).name or m,
            "path": m,
            "kind": kind_of[m],
            "group": group_of[m],
            "rank": module_rank[m],
            "order": module_order[m],
            "symbols": symbols[m],
            "files": files_in[m],
            "fan_in": fan_in[m],
            "fan_out": fan_out[m],
            "entry": fan_in[m] == 0 and fan_out[m] > 0,
            "instability": instability[m],
            "layer": layer_of.get(m),
            "role": role_of[m],
            "summary": summary_for(m, kind_of[m]),
            "ext_in": ext_in[m],
            "ext_out": ext_out[m],
        }
        for m in modules
    ]
    ranked_edges = sorted(agg.items(), key=lambda kv: (-kv[1]["weight"], kv[0]))
    out_edges = [
        {
            "src": a,
            "dst": b,
            "weight": slot["weight"],
            "types": dict(slot["types"]),
            "class": edge_class[(a, b)],
            "cycle": (a, b) in module_cycle,
            "upward": (a, b) in upward,
            "layer_violation": (a, b) in violations,
            "top": [name for name, _ in slot["targets"].most_common(_TOP_SYMBOLS) if name],
        }
        for (a, b), slot in ranked_edges[:MAX_EDGES]
    ]
    return {
        "branch": branch,
        "level": "folder" if level == "mixed" else level,
        "scope": scope,
        "include_tests": include_tests,
        "totals": {
            "files": len(module_of_file),
            "modules": len(out_modules),
            "hidden_modules": hidden,
            "edges": len(agg),
            "shown_edges": len(out_edges),
            "cycle_edges": len(module_cycle),
            "upward_edges": len(upward),
            "ext_in": sum(ext_in.values()),
            "ext_out": sum(ext_out.values()),
        },
        "groups": out_groups,
        "modules": out_modules,
        "edges": out_edges,
        "layers": layers,
        "roles": {r: ROLE_LABEL[r] for r in sorted({*role_of.values()}, key=ROLE_ORDER.index)},
        "diagnostics": _diagnostics(
            modules, weights, edge_class, module_cycle, upward, violations, layer_of,
            symbols, fan_in, fan_out, instability,
        ),
    }


EDGE_LINKS_LIMIT = 300


def edge_links(
    db: CognoiaDB,
    branch: str,
    src: list[str],
    dst: list[str],
    *,
    scope: str = "",
    include_tests: bool = False,
    max_modules: int = MAX_MODULES,
    limit: int = EDGE_LINKS_LIMIT,
) -> dict[str, Any]:
    """The symbol-level links behind one arrow of the diagram: who in `src` uses what in `dst`.

    `src` / `dst` are module ids of the same view (`scope`, `include_tests`) of `build_architecture`;
    several ids sum a folder-to-folder arrow. Modules are resolved with the view's own file mapping,
    since a folder box at one depth does not contain the deeper folders drawn as their own boxes.
    """
    _, module_of_file, _ = _module_map(db, branch, _norm_scope(scope), include_tests, max_modules)
    src_set, dst_set = set(src), set(dst)
    src_files = sorted(f for f, m in module_of_file.items() if m in src_set)
    dst_files = sorted(f for f, m in module_of_file.items() if m in dst_set)
    if not src_files or not dst_files:
        return {"total": 0, "links": []}
    types = sorted(ARCH_EDGE_TYPES)
    db.struct_conn.execute("CREATE TEMP TABLE IF NOT EXISTS _arch_src(path TEXT PRIMARY KEY)")
    db.struct_conn.execute("CREATE TEMP TABLE IF NOT EXISTS _arch_dst(path TEXT PRIMARY KEY)")
    try:
        db.struct_conn.executemany("INSERT INTO _arch_src VALUES (?)", [(f,) for f in src_files])
        db.struct_conn.executemany("INSERT INTO _arch_dst VALUES (?)", [(f,) for f in dst_files])
        rows = db.struct_conn.execute(
            f"""
            SELECT e.edge_type, e.confidence, s.id AS src_id, s.name AS src_name, sf.path AS src_path,
                   s.start_line AS src_line, d.id AS dst_id, d.name AS dst_name, df.path AS dst_path,
                   d.start_line AS dst_line, d.kind AS dst_kind
            FROM code_edges e
            JOIN code_nodes s ON s.id = e.src_id JOIN files sf ON sf.id = s.file_id
            JOIN code_nodes d ON d.id = e.dst_id JOIN files df ON df.id = d.file_id
            WHERE s.branch = ? AND e.edge_type IN ({",".join("?" * len(types))})
              AND sf.path IN (SELECT path FROM _arch_src) AND df.path IN (SELECT path FROM _arch_dst)
              AND sf.path != df.path
            ORDER BY sf.path, s.start_line, df.path, d.start_line
            """,
            (branch, *types),
        ).fetchall()
    finally:
        db.struct_conn.execute("DELETE FROM _arch_src")
        db.struct_conn.execute("DELETE FROM _arch_dst")
    return {"total": len(rows), "links": [dict(r) for r in rows[:limit]]}


def _group_name(group: dict[str, Any]) -> str:
    return group["path"] + (f" (part {group['part']})" if group["part"] > 1 else "")


def _folder_links(arch: dict[str, Any]) -> Counter[tuple[str, str]]:
    """Folder-to-folder weights (code and SQL edges), the summary drawn by default."""
    group_of = {m["id"]: m["group"] for m in arch["modules"]}
    links: Counter[tuple[str, str]] = Counter()
    for e in arch["edges"]:
        ga, gb = group_of[e["src"]], group_of[e["dst"]]
        if e["class"] != "inferred" and ga != gb:
            links[(ga, gb)] += e["weight"]
    return links


def architecture_summary(arch: dict[str, Any], *, max_links: int = 40) -> dict[str, Any]:
    """Token-cheap view of `build_architecture` for agents: layers, folders, links, problems."""
    groups = {g["id"]: g for g in arch["groups"]}
    bands: dict[int, list[str]] = defaultdict(list)
    for g in sorted(arch["groups"], key=lambda g: (g["rank"], g["order"])):
        bands[g["rank"]].append(_group_name(g))
    folders: dict[str, list[str]] = defaultdict(list)
    for m in sorted(arch["modules"], key=lambda m: (m["group"], m["rank"], m["order"])):
        folders[_group_name(groups[m["group"]])].append(
            f"{m['label']} ({m['symbols']} symbols, used by {m['fan_in']}, uses {m['fan_out']})"
        )
    links = _folder_links(arch)
    return {
        "branch": arch["branch"],
        "level": arch["level"],
        "totals": arch["totals"],
        "layers_top_down": [bands[r] for r in sorted(bands)],
        "folders": dict(folders),
        "entry_points": [m["path"] for m in arch["modules"] if m["entry"]],
        "roles": {
            role: [m["path"] for m in arch["modules"] if m.get("role") == role][:15]
            for role in arch.get("roles", {})
        },
        "folder_links": [
            f"{_group_name(groups[a])} -> {_group_name(groups[b])} ({w})" for (a, b), w in links.most_common(max_links)
        ],
        "diagnostics": arch["diagnostics"],
    }


def _mermaid_text(text: str) -> str:
    return text.replace('"', "#quot;")


def to_mermaid(arch: dict[str, Any], *, files: bool = False) -> str:
    """Mermaid flowchart: a subgraph per folder, a node per module.

    Edges are folder-to-folder sums by default (readable at a glance) or, with `files`, one
    per pair of modules. Cycles are red, layer violations orange, entry points outlined.
    """
    gid = {g["id"]: f"g{i}" for i, g in enumerate(arch["groups"])}
    mid = {m["id"]: f"m{i}" for i, m in enumerate(arch["modules"])}
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in arch["modules"]:
        by_group[m["group"]].append(m)
    lines = ["flowchart TD"]
    for g in sorted(arch["groups"], key=lambda g: (g["rank"], g["order"])):
        title = g["label"] + (" (cont.)" if g["part"] > 1 else "")
        lines.append(f'  subgraph {gid[g["id"]]}["{_mermaid_text(title)}"]')
        for m in sorted(by_group[g["id"]], key=lambda m: (m["rank"], m["order"])):
            lines.append(f'    {mid[m["id"]]}["{_mermaid_text(m["label"])}"]')
        lines.append("  end")

    styles: list[str] = []
    n = 0
    if files:
        for e in arch["edges"]:
            if e["class"] == "inferred":
                continue
            arrow = "-.->" if e["class"] == "sql" else "-->"
            lines.append(f"  {mid[e['src']]} {arrow}|{e['weight']}| {mid[e['dst']]}")
            if e["cycle"]:
                styles.append(f"  linkStyle {n} stroke:#dc2626,stroke-width:2px")
            elif e["layer_violation"]:
                styles.append(f"  linkStyle {n} stroke:#d97706,stroke-width:2px")
            n += 1
    else:
        group_of = {m["id"]: m["group"] for m in arch["modules"]}
        bad = {(group_of[e["src"]], group_of[e["dst"]]) for e in arch["edges"] if e["cycle"]}
        crossed = {(group_of[e["src"]], group_of[e["dst"]]) for e in arch["edges"] if e["layer_violation"]}
        for (a, b), w in sorted(_folder_links(arch).items(), key=lambda kv: -kv[1]):
            lines.append(f"  {gid[a]} -->|{w}| {gid[b]}")
            if (a, b) in bad:
                styles.append(f"  linkStyle {n} stroke:#dc2626,stroke-width:2px")
            elif (a, b) in crossed:
                styles.append(f"  linkStyle {n} stroke:#d97706,stroke-width:2px")
            n += 1
    lines.extend(styles)
    in_cycle = {x for e in arch["edges"] if e["cycle"] for x in (e["src"], e["dst"])}
    entries = [mid[m["id"]] for m in arch["modules"] if m["entry"]]
    cyclic = [mid[m] for m in sorted(in_cycle)]
    lines.append("  classDef entry stroke:#2563eb,stroke-width:3px")
    lines.append("  classDef cycle stroke:#dc2626,stroke-width:2px")
    if entries:
        lines.append(f"  class {','.join(entries)} entry")
    if cyclic:
        lines.append(f"  class {','.join(cyclic)} cycle")
    return "\n".join(lines) + "\n"
