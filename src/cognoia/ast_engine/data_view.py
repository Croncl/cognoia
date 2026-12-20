"""The "Data and AI" view (ADR-050): which tables and indexes exist, who reads and writes
them, which AI models and libraries the code uses, and where they meet.

Built from the `data_refs` stored at index time, plus the graph and the function bodies for
the flows (a call on an object, `db.save(...)`, is not a resolved CALLS edge, so called names
are read from the source). Nothing here runs a model.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

from cognoia.ast_engine.data_refs import store_category
from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.storage.db import CognoiaDB

_AI_CATEGORIES = ("llm", "local_model", "framework")
_NOT_AI_LIBS = {"MCP"}  # a tool protocol, not a model
_CALLED = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_GENERIC_NAMES = {
    "__init__", "run", "get", "set", "close", "main", "execute", "search", "query", "load", "save", "update",
    "add", "delete", "insert", "create", "open", "read", "write", "commit", "init", "build", "call", "encode",
}
_MAX_FLOW_FILES = 4000
_ENGINE_RANK = {"vec0": 0, "pgvector": 0, "chroma": 0, "qdrant": 0, "lancedb": 0, "pinecone": 0, "faiss": 0,
                "fts5": 1, "fts4": 1, "fts3": 1, "tsvector": 1, "rtree": 2, "orm": 3, "view": 3, "table": 4}


def _ref(r: Any) -> dict[str, Any]:
    file_path = r["file_path"]
    symbol = r["symbol"] if r["symbol"] and r["symbol_kind"] != "file" else PurePosixPath(file_path).name
    return {"node": r["node_id"], "symbol": symbol, "file": file_path, "line": r["line"]}


def _dedupe(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per holder symbol (its first line), with how many times it appears."""
    out: dict[str, dict[str, Any]] = {}
    for x in refs:
        if x["node"] in out:
            out[x["node"]]["count"] += 1
        else:
            out[x["node"]] = {**x, "count": 1}
    return sorted(out.values(), key=lambda x: (x["file"], x["line"] or 0))


def build_data_view(
    db: CognoiaDB, branch: str, repo_root: Path | None = None, *, include_tests: bool = False
) -> dict[str, Any]:
    """Data and AI view of the branch: stores, models and the code that touches them."""
    rows = [r for r in db.get_data_refs(branch) if include_tests or not is_test_path(r["file_path"])]

    # ---- stores ----
    creates: dict[str, list[Any]] = defaultdict(list)
    access: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        if r["kind"] == "store":
            (creates if r["op"] == "create" else access)[r["name"]].append(r)
    stores: list[dict[str, Any]] = []
    for name in sorted(set(creates) | set(access)):
        made = creates.get(name, [])
        used = access.get(name, [])
        if not made and len({r["node_id"] for r in used}) < 2:
            continue  # a name read once and never created: more likely prose than a table
        engines = sorted({r["engine"] or "table" for r in made}, key=lambda e: _ENGINE_RANK.get(e, 2))
        engine = engines[0] if engines else "table"
        dims = [r["dim"] for r in made if r["dim"]]
        stores.append({
            "id": f"store:{name}",
            "name": name,
            "engine": engine,
            "category": store_category(engine),
            "dim": dims[0] if dims else None,
            "external": not made,
            "defined_in": [_ref(r) for r in made],
            "writers": _dedupe([_ref(r) for r in used if r["op"] == "write"]),
            "readers": _dedupe([_ref(r) for r in used if r["op"] == "read"]),
        })

    # ---- models and libraries ----
    models: dict[str, dict[str, Any]] = {}
    libraries: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["kind"] == "model":
            m = models.setdefault(r["name"], {
                "id": f"model:{r['name']}", "name": r["name"], "kind": r["engine"], "provider": r["detail"],
                "dim": None, "refs": [],
            })
            m["dim"] = m["dim"] or r["dim"]
            m["refs"].append(_ref(r))
        elif r["kind"] == "library":
            lib = libraries.setdefault(r["name"], {
                "id": f"lib:{r['name']}", "name": r["name"], "category": r["engine"], "modules": [], "refs": [],
            })
            if r["detail"] not in lib["modules"]:
                lib["modules"].append(r["detail"])
            lib["refs"].append(_ref(r))
    for item in [*models.values(), *libraries.values()]:
        item["refs"] = _dedupe(item["refs"])

    # ---- the code column: one entry per file that touches any of the above ----
    shown_stores = {s["name"] for s in stores}
    files: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["kind"] == "store" and r["name"] not in shown_stores:
            continue
        f = files.setdefault(r["file_path"], {"path": r["file_path"], "stores": {}, "models": [], "libraries": []})
        if r["kind"] == "store":
            ops = f["stores"].setdefault(r["name"], [])
            if r["op"] not in ops:
                ops.append(r["op"])
        elif r["kind"] == "model" and r["name"] not in f["models"]:
            f["models"].append(r["name"])
        elif r["kind"] == "library" and r["name"] not in f["libraries"]:
            f["libraries"].append(r["name"])

    view = {
        "branch": branch,
        "include_tests": include_tests,
        "stores": stores,
        "models": sorted(models.values(), key=lambda m: (m["kind"], m["name"])),
        "libraries": sorted(libraries.values(), key=lambda x: (x["category"], x["name"])),
        "files": sorted(files.values(), key=lambda f: f["path"]),
        "flows": [],
    }
    if repo_root is not None:
        view["flows"] = _flows(db, branch, repo_root, rows, stores, include_tests)
    view["totals"] = {
        "stores": len(stores),
        "vector": sum(s["category"] == "vector" for s in stores),
        "text_index": sum(s["category"] == "text_index" for s in stores),
        "relational": sum(s["category"] == "relational" for s in stores),
        "models": len(models),
        "libraries": len(libraries),
        "files": len(files),
        "flows": len(view["flows"]),
    }
    return view


# ---------- flows: AI model or library -> code -> vector/text store ----------
def _short(node_id: str) -> str:
    return node_id.split("::", 1)[-1].rsplit(".", 1)[-1]


def _flows(
    db: CognoiaDB, branch: str, repo_root: Path, rows: list[Any], stores: list[dict[str, Any]], include_tests: bool
) -> list[dict[str, Any]]:
    nodes = {n["id"]: n for n in db.get_all_nodes(branch)}
    by_file: dict[str, list[Any]] = defaultdict(list)
    for n in nodes.values():
        by_file[n["file_path"]].append(n)

    def unit(node_id: str) -> set[str]:
        """The symbol a reference sits in, widened to its whole class (a model named in
        `__init__` is used by the other methods)."""
        n = nodes.get(node_id)
        if n is None:
            return set()
        qual = node_id.split("::", 1)[-1]
        if n["kind"] == "file":
            return {x["id"] for x in by_file[n["file_path"]] if x["kind"] in ("function", "method", "class")}
        top = qual.split(".", 1)[0]
        prefix = node_id[: -len(qual)] + top
        return {x["id"] for x in by_file[n["file_path"]] if x["id"] == prefix or x["id"].startswith(prefix + ".")}

    # AI sources: per file, the models it names (or else its AI libraries) and the code around them.
    ai_by_file: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["kind"] == "library" and (r["engine"] not in _AI_CATEGORIES or r["name"] in _NOT_AI_LIBS):
            continue
        if r["kind"] not in ("model", "library"):
            continue
        src = ai_by_file.setdefault(r["file_path"], {"models": [], "libraries": [], "holders": set()})
        key = "models" if r["kind"] == "model" else "libraries"
        if r["name"] not in src[key]:
            src[key].append(r["name"])
        src["holders"].add(r["node_id"])
    lib_files = {p for p, s in ai_by_file.items() if s["libraries"]}
    models_with_lib = {m for p in lib_files for m in ai_by_file[p]["models"]}
    sources: list[tuple[str, set[str]]] = []
    for path, s in sorted(ai_by_file.items()):
        if not s["libraries"] and all(m in models_with_lib for m in s["models"]):
            continue  # a model only configured here (settings), used where its library is
        label = ", ".join(s["models"]) if s["models"] else ", ".join(s["libraries"])
        if s["models"] and s["libraries"]:
            label += f" ({', '.join(s['libraries'])})"
        members: set[str] = set()
        for h in s["holders"]:
            members |= unit(h)
        if members:
            sources.append((label, members))

    targets: list[tuple[str, str, set[str]]] = []  # (store, op, holders)
    for st in stores:
        if st["category"] == "relational":
            continue
        for op, refs in (("write", st["writers"]), ("read", st["readers"])):
            holders = {x["node"] for x in refs if x["node"] in nodes and nodes[x["node"]]["kind"] != "file"}
            if holders:
                targets.append((st["name"], op, holders))
    if not sources or not targets:
        return []

    # Names a body can call to reach a source or a target.
    name_to: dict[str, set[tuple[str, int]]] = defaultdict(set)  # name -> {("s", i) | ("t", j)}
    member_of: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for i, (_, members) in enumerate(sources):
        for m in members:
            member_of[m].add(("s", i))
            name_to[_short(m)].add(("s", i))
    for j, (_, _, holders) in enumerate(targets):
        for h in holders:
            member_of[h].add(("t", j))
            name_to[_short(h)].add(("t", j))
    for name in list(name_to):
        if name in _GENERIC_NAMES or len(name) < 5:
            del name_to[name]

    # Called names per function, from the source (resolved CALLS miss `obj.method()`).
    code_files = [p for p, ns in by_file.items() if any(n["kind"] in ("function", "method") for n in ns)]
    code_files = [p for p in code_files if include_tests or not is_test_path(p)][:_MAX_FLOW_FILES]
    direct: dict[str, dict[tuple[str, int], int]] = {}
    for path in code_files:
        try:
            lines = (repo_root / path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for n in by_file[path]:
            if n["kind"] not in ("function", "method") or not n["start_line"]:
                continue
            reach = {k: 0 for k in member_of.get(n["id"], ())}
            body = "\n".join(lines[n["start_line"] - 1 : n["end_line"]])
            for called in set(_CALLED.findall(body)):
                for k in name_to.get(called, ()):
                    reach.setdefault(k, 1)
            if reach:
                direct[n["id"]] = reach

    calls: dict[str, set[str]] = defaultdict(set)
    for e in db.get_all_edges(branch):
        if e["edge_type"] == "CALLS":
            calls[e["src_id"]].add(e["dst_id"])

    found: dict[tuple[int, int], list[tuple[int, str]]] = defaultdict(list)
    for nid, reach in list(direct.items()):
        full = dict(reach)
        for child in calls.get(nid, ()):
            for k, d in direct.get(child, {}).items():
                if d + 1 <= 2 and d + 1 < full.get(k, 99):
                    full[k] = d + 1
        srcs = {k[1]: d for k, d in full.items() if k[0] == "s"}
        tgts = {k[1]: d for k, d in full.items() if k[0] == "t"}
        for i, ds in srcs.items():
            for j, dt in tgts.items():
                if ds + dt > 0:
                    found[(i, j)].append((ds + dt, nid))

    flows: list[dict[str, Any]] = []
    for (i, j), via in found.items():
        via.sort(key=lambda x: (x[0], x[1]))
        store, op, _ = targets[j]
        best = via[0][0]
        flows.append({
            "source": sources[i][0],
            "store": store,
            "op": op,
            "hops": best,
            "via": [
                {"node": nid, "symbol": nodes[nid]["name"], "file": nodes[nid]["file_path"],
                 "line": nodes[nid]["start_line"]}
                for d, nid in via if d == best
            ][:4],
        })
    flows.sort(key=lambda f: (f["hops"], f["source"], f["store"], f["op"]))
    return flows[:60]


# ---------- text and Mermaid ----------
def _store_text(s: dict[str, Any]) -> str:
    tag = s["engine"] + (f", {s['dim']}d" if s["dim"] else "")
    where = s["defined_in"][0]["file"] if s["defined_in"] else "not created in this repo"
    return f"{s['name']} ({tag}) in {where}: written by {len(s['writers'])}, read by {len(s['readers'])}"


def data_summary(view: dict[str, Any], *, limit: int = 40) -> dict[str, Any]:
    """Compact form for an agent or the terminal."""
    by_cat: dict[str, list[str]] = defaultdict(list)
    for s in view["stores"]:
        by_cat[s["category"]].append(_store_text(s))
    models = [
        f"{m['name']} ({m['kind']}{', ' + m['provider'] if m['provider'] else ''}{', ' + str(m['dim']) + 'd' if m['dim'] else ''}): "
        + ", ".join(sorted({x["file"] for x in m["refs"]}))
        for m in view["models"]
    ]
    libraries = [
        f"{x['name']} [{x['category']}]: " + ", ".join(sorted({r["file"] for r in x["refs"]})[:6])
        for x in view["libraries"]
    ]
    flows = [
        f"{f['source']} -> {', '.join(v['symbol'] for v in f['via'])} -> {f['store']} ({f['op']})"
        for f in view["flows"]
    ]
    return {
        "branch": view["branch"],
        "totals": view["totals"],
        "vector_stores": by_cat.get("vector", [])[:limit],
        "text_indexes": by_cat.get("text_index", [])[:limit],
        "tables": by_cat.get("relational", [])[:limit],
        "models": models[:limit],
        "libraries": libraries[:limit],
        "flows": flows[:limit],
        "not_visible": "names built at runtime, dynamic SQL, what is sent to external APIs",
    }


def _mm(text: str) -> str:
    return re.sub(r'["<>]', "'", text)


def data_to_mermaid(view: dict[str, Any], *, tables: bool = True) -> str:
    """Mermaid flowchart, left to right: AI models and libraries, the code files, the stores."""
    stores = [s for s in view["stores"] if tables or s["category"] != "relational"]
    shown = {s["name"] for s in stores}
    files = [f for f in view["files"] if f["models"] or f["libraries"] or set(f["stores"]) & shown]
    sid = {s["name"]: f"s{i}" for i, s in enumerate(stores)}
    fid = {f["path"]: f"f{i}" for i, f in enumerate(files)}
    mid: dict[str, str] = {}
    lines = ["flowchart LR", '  subgraph AI["AI models and libraries"]']
    for i, m in enumerate(view["models"]):
        mid[m["name"]] = f"m{i}"
        sub = " · ".join(x for x in (m["kind"], m["provider"], f"{m['dim']}d" if m["dim"] else "") if x)
        lines.append(f'    m{i}["{_mm(m["name"])}<br/><small>{_mm(sub)}</small>"]')
    for i, x in enumerate(view["libraries"]):
        mid[x["name"]] = f"l{i}"
        lines.append(f'    l{i}(["{_mm(x["name"])}<br/><small>{x["category"]}</small>"])')
    lines += ["  end", '  subgraph CODE["Code"]']
    lines += [f'    {fid[f["path"]]}["{_mm(f["path"])}"]' for f in files]
    lines += ["  end", '  subgraph DATA["Storage"]']
    for s in stores:
        tag = s["engine"] + (f" · {s['dim']}d" if s["dim"] else "")
        lines.append(f'    {sid[s["name"]]}[("{_mm(s["name"])}<br/><small>{_mm(tag)}</small>")]')
    lines.append("  end")
    for f in files:
        for name in f["models"] + f["libraries"]:
            if name in mid:
                lines.append(f"  {mid[name]} -.-> {fid[f['path']]}")
        for name, ops in f["stores"].items():
            if name not in sid:
                continue
            if "write" in ops:
                lines.append(f"  {fid[f['path']]} ==>|write| {sid[name]}")
            if "read" in ops:
                lines.append(f"  {fid[f['path']]} -.->|read| {sid[name]}")
            if ops == ["create"]:
                lines.append(f"  {fid[f['path']]} -.-|create| {sid[name]}")
    return "\n".join(lines) + "\n"
