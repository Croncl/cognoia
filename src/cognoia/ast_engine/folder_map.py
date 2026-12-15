"""Folder map: the graph summed up level by level, for an overview of a repository of any size.

A browser cannot draw 600k symbols (ADR-033 already cut the full graph at 3,000), but it can
draw the 20 folders of one level with the links between them. `FolderIndex` keeps, per file,
its symbol count and the number of code links to every other file; one level of any folder is
then a sum over that index, without touching the symbols again (ADR-055).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from cognoia.storage.db import CognoiaDB

# Links counted between folders: code use (doc mentions would link every folder to the README).
_CODE_EDGES = ("CALLS", "IMPORTS", "INHERITS", "IMPLEMENTS", "QUERIES", "REFERENCES", "CELL_USES")
MAX_CHILDREN = 150  # more boxes than this is no overview: the smallest are summed in one "other"
MAX_LINKS = 400
OTHER = "(outros)"


@dataclass
class FolderIndex:
    branch: str
    paths: dict[int, str] = field(default_factory=dict)  # file id -> path
    symbols: dict[int, int] = field(default_factory=dict)  # file id -> symbols (files excluded)
    memories: dict[int, int] = field(default_factory=dict)  # file id -> memories anchored there
    kinds: dict[int, str] = field(default_factory=dict)  # file id -> code | doc | config | ...
    # (src file, dst file) -> [links, of which inferred from a name only]
    pairs: dict[tuple[int, int], list[int]] = field(default_factory=dict)

    @property
    def total_symbols(self) -> int:
        return sum(self.symbols.values())


def build_folder_index(db: CognoiaDB, branch: str) -> FolderIndex:
    idx = FolderIndex(branch)
    conn = db.struct_conn
    for fid, path, kind in conn.execute("SELECT id, path, kind FROM files WHERE branch = ?", (branch,)):
        idx.paths[fid] = path
        idx.kinds[fid] = kind
    for fid, n in conn.execute(
        "SELECT file_id, COUNT(*) FROM code_nodes WHERE branch = ? AND kind != 'file' GROUP BY file_id", (branch,)
    ):
        idx.symbols[fid] = n
    marks = ",".join("?" * len(_CODE_EDGES))
    for src, dst, n, inferred in conn.execute(
        f"""
        SELECT s.file_id, d.file_id, COUNT(*), SUM(e.confidence != 'EXTRACTED')
        FROM code_edges e
        JOIN code_nodes s ON s.id = e.src_id
        JOIN code_nodes d ON d.id = e.dst_id
        WHERE s.branch = ? AND e.edge_type IN ({marks}) AND s.file_id != d.file_id
        GROUP BY s.file_id, d.file_id
        """,
        (branch, *_CODE_EDGES),
    ):
        idx.pairs[(src, dst)] = [n, inferred or 0]
    try:
        db.ensure_attached()
        rows = conn.execute(
            """
            SELECT n.file_id, COUNT(DISTINCT l.memory_id) FROM mem.memory_links l
            JOIN mem.memories m ON m.id = l.memory_id AND m.status != 'superseded'
            JOIN code_nodes n ON n.id = l.target_id
            WHERE n.branch = ? GROUP BY n.file_id
            """,
            (branch,),
        ).fetchall()
        idx.memories = {fid: n for fid, n in rows}
    except Exception:  # noqa: BLE001 - memory counts are a decoration of the map
        idx.memories = {}
    return idx


def _norm(path: str) -> str:
    p = (path or "").strip().strip("/")
    return "" if p in ("", ".") else p


def _child_of(file_path: str, prefix: str) -> tuple[str, bool] | None:
    """(child name, is a folder) of `file_path` one level under `prefix`, or None if outside."""
    if prefix:
        if file_path == prefix:
            return file_path.rsplit("/", 1)[-1], False
        if not file_path.startswith(prefix + "/"):
            return None
        rest = file_path[len(prefix) + 1 :]
    else:
        rest = file_path
    head, sep, _ = rest.partition("/")
    return head, bool(sep)


def _group_of(file_path: str, depth: int) -> str:
    """The folder that stands for `file_path` among the neighbours of a folder at `depth`."""
    parts = file_path.split("/")[:-1]
    return "/".join(parts[: max(1, depth)]) or "(raiz)"


def folder_level(idx: FolderIndex, path: str = "") -> dict[str, Any]:
    """One level of the map: the children of `path` (folders and files) and the links between them."""
    prefix = _norm(path)
    child_of_file: dict[int, str] = {}
    children: dict[str, dict[str, Any]] = {}
    for fid, fpath in idx.paths.items():
        hit = _child_of(fpath, prefix)
        if hit is None:
            continue
        name, is_dir = hit
        child_path = f"{prefix}/{name}" if prefix else name
        c = children.get(child_path)
        if c is None:
            c = children[child_path] = {
                "path": child_path, "name": name, "type": "dir" if is_dir else "file",
                "files": 0, "symbols": 0, "memories": 0, "kinds": defaultdict(int),
                "links_in": 0, "links_out": 0, "ext_in": 0, "ext_out": 0,
            }
        c["files"] += 1
        c["symbols"] += idx.symbols.get(fid, 0)
        c["memories"] += idx.memories.get(fid, 0)
        c["kinds"][idx.kinds.get(fid, "code")] += idx.symbols.get(fid, 0) or 1
        child_of_file[fid] = child_path
    if not children:
        raise KeyError(f"no indexed files under {prefix or '.'!r}")

    # keep the largest boxes; the rest become one "other" box so the level stays readable
    ranked = sorted(children.values(), key=lambda c: (-c["symbols"], -c["files"], c["path"]))
    if len(ranked) > MAX_CHILDREN:
        rest = ranked[MAX_CHILDREN - 1 :]
        other_path = f"{prefix}/{OTHER}" if prefix else OTHER
        other = {
            "path": other_path, "name": f"{OTHER} {len(rest)}", "type": "other", "files": 0, "symbols": 0,
            "memories": 0, "kinds": defaultdict(int), "links_in": 0, "links_out": 0, "ext_in": 0, "ext_out": 0,
            "members": len(rest),
        }
        folded = {c["path"] for c in rest}
        for c in rest:
            for k in ("files", "symbols", "memories"):
                other[k] += c[k]
        for fid, cp in child_of_file.items():
            if cp in folded:
                child_of_file[fid] = other_path
        ranked = [*ranked[: MAX_CHILDREN - 1], other]
        children = {c["path"]: c for c in ranked}

    links: dict[tuple[str, str], list[int]] = {}
    for (src, dst), (n, inferred) in idx.pairs.items():
        a, b = child_of_file.get(src), child_of_file.get(dst)
        if a is None and b is None:
            continue
        if a is not None and b is not None:
            if a == b:
                continue
            cur = links.setdefault((a, b), [0, 0])
            cur[0] += n
            cur[1] += inferred
            children[a]["links_out"] += n
            children[b]["links_in"] += n
        elif a is not None:
            children[a]["ext_out"] += n
        else:
            children[b]["ext_in"] += n

    link_list = sorted(
        ({"src": a, "dst": b, "weight": n, "inferred": inf} for (a, b), (n, inf) in links.items()),
        key=lambda e: -e["weight"],
    )
    total_links = len(link_list)
    for c in children.values():
        c["kinds"] = dict(c["kinds"])
    parent = prefix.rsplit("/", 1)[0] if "/" in prefix else ("" if prefix else None)
    return {
        "branch": idx.branch,
        "path": prefix,
        "parent": parent,
        "files": sum(c["files"] for c in children.values()),
        "symbols": sum(c["symbols"] for c in children.values()),
        "children": sorted(children.values(), key=lambda c: (c["type"] == "other", -c["symbols"], c["path"])),
        "links": link_list[:MAX_LINKS],
        "links_total": total_links,
    }


def folder_detail(db: CognoiaDB, idx: FolderIndex, path: str, *, top: int = 12) -> dict[str, Any]:
    """What a box of the map holds and how it connects: its most used symbols, the folders it
    uses and the folders that use it (outside it), with link counts."""
    prefix = _norm(path)
    inside = {fid for fid, p in idx.paths.items() if _child_of(p, prefix) is not None} if prefix else set(idx.paths)
    depth = prefix.count("/") + 1 if prefix else 1
    uses: dict[str, int] = defaultdict(int)
    used_by: dict[str, int] = defaultdict(int)
    for (src, dst), (n, _inf) in idx.pairs.items():
        si, di = src in inside, dst in inside
        if si and not di:
            uses[_group_of(idx.paths[dst], depth)] += n
        elif di and not si:
            used_by[_group_of(idx.paths[src], depth)] += n
    params: list[Any] = [idx.branch]
    where = "n.branch = ? AND n.kind != 'file'"
    if prefix:
        esc = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where += " AND (f.path = ? OR f.path LIKE ? ESCAPE '\\')"
        params += [prefix, f"{esc}/%"]
    hubs = [
        {"id": r[0], "name": r[1], "kind": r[2], "file": r[3], "lines": f"{r[4]}-{r[5]}", "used_by": r[6]}
        for r in db.struct_conn.execute(
            f"""
            SELECT n.id, n.name, n.kind, f.path, n.start_line, n.end_line,
                   (SELECT COUNT(*) FROM code_edges e WHERE e.dst_id = n.id AND e.edge_type != 'DOCUMENTS') AS used
            FROM code_nodes n JOIN files f ON f.id = n.file_id
            WHERE {where}
            ORDER BY n.degree_score DESC LIMIT ?
            """,
            (*params, top),
        )
    ]
    def ranked(d: dict[str, int]) -> list[dict[str, Any]]:
        return [{"path": k, "links": v} for k, v in sorted(d.items(), key=lambda kv: -kv[1])[:top]]

    return {
        "path": prefix,
        "files": len(inside),
        "symbols": sum(idx.symbols.get(f, 0) for f in inside),
        "hubs": hubs,
        "uses": ranked(uses),
        "used_by": ranked(used_by),
    }
