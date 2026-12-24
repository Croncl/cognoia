"""Turn the anchors an agent passes to `remember` into the ids stored in the graph.

Code node ids carry the branch (`master:src/x.py::f`), while the tools show them
without it (`src/x.py::f`) and agents often pass a bare name (`f`). A link stored in
any form but the full id never matches the graph, so the memory never goes stale.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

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


def anchor_links(
    db: CognoiaDB, branch: str, targets: Iterable[str], *, scope: str = "symbol", relation: str = "ABOUT"
) -> tuple[list[dict[str, Any]], list[str]]:
    """(links for `store_memory`, targets not found). A path is a `file` link, a symbol a `node`."""
    ids, unknown = resolve_anchors(db, branch, targets, scope=scope)
    files = db.get_files_map(branch)
    return [
        {
            "target_id": t,
            "target_kind": "file" if t in files or scope == "module" else "node",
            "relation": relation,
        }
        for t in ids
    ], unknown
