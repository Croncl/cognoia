"""Turn the anchors an agent passes to `remember` into the ids stored in the graph.

Code node ids carry the branch (`master:src/x.py::f`), while the tools show them
without it (`src/x.py::f`) and agents often pass a bare name (`f`). A link stored in
any form but the full id never matches the graph, so the memory never goes stale.
`src/x.py:120-124` cites lines: the anchor is the symbol that holds them (`citations`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from cognoia.ast_engine.detect import compute_sha256_bytes
from cognoia.memory_engine.citations import make_cite, parse_cited, read_lines
from cognoia.storage.db import CognoiaDB


def resolve_anchor(db: CognoiaDB, branch: str, target: str, *, scope: str = "symbol") -> str | None:
    """Return the stored id for `target`, or None when the graph has no such anchor."""
    if target in db.get_files_map(branch):  # a file is anchored by its path, in any scope
        return target
    if scope == "module":
        return None
    if db.get_node(target) is not None:
        return target
    if "::" in target:  # short id as the tools print it
        full = f"{branch}:{target}"
        return full if db.get_node(full) is not None else None
    matches = db.find_nodes_by_name(target, branch=branch)
    return matches[0]["id"] if len(matches) == 1 else None  # bare name, only when unambiguous


def resolve_anchors(
    db: CognoiaDB, branch: str, targets: Iterable[str], *, scope: str = "symbol"
) -> tuple[list[str], list[str]]:
    """(ids to store, targets not found). Unknown targets are kept as given."""
    stored: list[str] = []
    unknown: list[str] = []
    for t in targets:
        found = resolve_anchor(db, branch, t, scope=scope)
        if found is None:
            unknown.append(t)
        if (found or t) not in stored:
            stored.append(found or t)
    return stored, sorted(set(unknown))


def _cited_anchor(db: CognoiaDB, branch: str, target: str) -> tuple[str, str | None] | None:
    """`src/a.py:120-124` -> (id of the innermost symbol holding those lines, cite), None when it
    is not that or cannot be checked. Lines outside any symbol belong to the file's node."""
    cited = parse_cited(target)
    row = db.get_files_map(branch).get(cited[0]) if cited else None
    if cited is None or row is None or row["kind"] == "notebook":  # a notebook's "lines" are cells
        return None
    path, first, last = cited
    try:
        current = compute_sha256_bytes((db.repo_root / path).read_bytes())
    except OSError:
        return None
    if str(row["file_hash"]).removeprefix("lite:") != current:
        return None  # the graph is behind the file: its line ranges would name the wrong symbol
    holders = [
        n for n in db.get_nodes_for_file(int(row["id"])).values()
        if n["start_line"] <= first and last <= n["end_line"]
    ]
    lines = read_lines(db.repo_root, path)
    if not holders or lines is None:
        return None
    # the file's node spans every line, so it wins only when nothing else holds them
    node = min(holders, key=lambda n: (n["end_line"] - n["start_line"], n["kind"] == "file"))
    return node["id"], make_cite(lines, (node["start_line"], node["end_line"]), (first, last))


def anchor_links(
    db: CognoiaDB, branch: str, targets: Iterable[str], *, scope: str = "symbol", relation: str = "ABOUT"
) -> tuple[list[dict[str, Any]], list[str]]:
    """(links for `store_memory`, targets not found). A path is a `file` link, a symbol a `node`;
    `path:line` is the symbol there, with the hash of the lines in `cite` (ADR-095)."""
    cites: dict[str, str | None] = {}
    plain: list[str] = []
    for t in targets:
        cited = _cited_anchor(db, branch, t) if scope != "module" else None
        if cited is None:
            plain.append(t)
            continue
        node_id, cite = cited
        before = cites.get(node_id, "")
        # two citations in one symbol share its link; one that cannot be checked covers it whole
        cites[node_id] = None if before is None or cite is None else f"{before} {cite}".strip()
    ids, unknown = resolve_anchors(db, branch, plain, scope=scope)
    cites.update(dict.fromkeys((i for i in ids if i in cites), None))  # also named whole
    ids += [i for i in cites if i not in ids]
    files = db.get_files_map(branch)
    return [
        {
            "target_id": t,
            "target_kind": "file" if t in files or scope == "module" else "node",
            "relation": relation,
            **({"cite": cites[t]} if cites.get(t) else {}),
        }
        for t in ids
    ], unknown
