"""Memories follow the code they describe when it moves (ADR-089).

A node id holds the file path and the class (`master:src/a.py::Foo.bar`), so a plain `git mv`
or a function taken to another module looks like a removal plus an addition. Replaying this
repository's history, 71% of the symbols that "disappeared" had only moved, with the same body.
Flagging their memories `stale` made people review notes that were still right, and the anchor
kept pointing at nothing afterwards.

Two steps, because the old and the new place are rarely stored at the same moment:

1. `note_removed` runs before a file's nodes leave the graph and writes down their hashes, only
   for files that have a memory anchored on them. It is part of the same transaction as the
   removal, so a run that dies in between is settled by the next one.
2. `settle_removed` runs once the new nodes are stored: what is found again gets its anchors
   rewritten, the rest is flagged. What stays unfound is kept (flagged once), so code removed
   now and pasted elsewhere before a later refresh is still followed.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cognoia.memory_engine.citations import flag_changed_body
from cognoia.storage.db import CognoiaDB

FILE_SUFFIX = "<file>"
_MAX_RECORDS = 200  # files with unfound anchors kept for later; the oldest go first


@dataclass
class MoveReport:
    """What `settle_removed` did: memory ids whose anchor was rewritten, and those flagged."""

    moved: set[str] = field(default_factory=set)
    stale: set[str] = field(default_factory=set)
    needs_review: set[str] = field(default_factory=set)


def _key(branch: str) -> str:
    return f"removed_nodes:{branch}"


def _load(db: CognoiaDB, branch: str) -> list[dict[str, Any]]:
    # A no-op write first: it takes the write lock of structure.db (and of it alone), so another
    # agent cannot add a record between this read and our save. The caller's commit releases it.
    db.struct_conn.execute("UPDATE meta SET value = value WHERE key = ?", (_key(branch),))
    raw = db.get_meta(_key(branch))
    return json.loads(raw) if raw else []


def _save(db: CognoiaDB, branch: str, records: list[dict[str, Any]]) -> None:
    """Without committing: the caller's transaction also holds the removal of the nodes."""
    db.struct_conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_key(branch), json.dumps(records[-_MAX_RECORDS:])),
    )


def note_removed(db: CognoiaDB, branch: str, path: str, rows: Mapping[str, Any]) -> None:
    """Write down the nodes of `path` that are about to leave the graph (`rows`: id -> row).

    Call it before they are deleted, and settle later with `settle_removed`."""
    if not rows or not db.anchored_targets([*rows, path], branch):
        return
    prefix = f"{branch}:{path}::"
    nodes = [
        [nid[len(prefix):], r["kind"], r["signature"] or "", r["signature_hash"], r["body_hash"]]
        for nid, r in rows.items()
    ]
    _save(db, branch, [*_load(db, branch), {"path": path, "nodes": nodes, "flagged": False}])


def _still_in_file(root: Path, path: str, signature: str) -> bool:
    """The declaration is still in the old file: it was lost to a syntax error, not moved."""
    try:
        text = (root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(signature) and re.sub(r"\s+", "", signature) in re.sub(r"\s+", "", text)


def _split(branch: str, node_id: str) -> tuple[str, str]:
    path, _, suffix = node_id[len(branch) + 1:].partition("::")
    return path, suffix


def _same_body(
    db: CognoiaDB, branch: str, records: list[dict[str, Any]], added: Collection[str]
) -> dict[tuple[int, str], str]:
    """(record index, suffix) -> id of the one node that now holds the same code.

    A copy that was already there counts only under the same qualified name. Boilerplate such as
    an identical `to_dict` in two classes would otherwise pull the notes of one to the other."""
    hashes = {n[4] for rec in records for n in rec["nodes"]}
    places: dict[tuple[str, str], list[str]] = {}
    for r in db.nodes_with_body(branch, hashes):
        places.setdefault((r["kind"], r["body_hash"]), []).append(r["id"])
    found: dict[tuple[int, str], str] = {}
    for i, rec in enumerate(records):
        name = Path(rec["path"]).name
        for suffix, kind, _, _, body in rec["nodes"]:
            same = places.get((kind, body), [])
            named = [c for c in same if _split(branch, c)[1] == suffix]
            fresh = [c for c in same if c in added]
            new_named = [c for c in named if c in added]
            # the most telling evidence first; a pool with several candidates decides nothing
            for pool in (
                new_named,
                [c for c in new_named if Path(_split(branch, c)[0]).name == name],
                fresh,
                named,
            ):
                if len(pool) == 1:
                    found[(i, suffix)] = pool[0]
                    break
    return found


def _file_moves(
    branch: str, records: list[dict[str, Any]], found: dict[tuple[int, str], str], files: Collection[str]
) -> dict[int, str]:
    """Record index -> new path, for files that are gone and whose code went mostly to one file.

    A renamed module usually has its imports edited too, so the whole-file hash seldom matches;
    where most of its symbols went says it."""
    moves: dict[int, str] = {}
    for i, rec in enumerate(records):
        if rec["path"] in files:
            continue
        whole = found.get((i, FILE_SUFFIX))
        if whole is not None:
            moves[i] = _split(branch, whole)[0]
            continue
        symbols = [n[0] for n in rec["nodes"] if n[0] != FILE_SUFFIX]
        votes = Counter(_split(branch, found[(i, s)])[0] for s in symbols if (i, s) in found)
        if votes:
            path, n = votes.most_common(1)[0]
            if n * 2 > len(symbols):
                moves[i] = path
    return moves


def settle_removed(
    db: CognoiaDB, branch: str, repo_root: Path, *, added: Collection[str] = (), committed: bool = True
) -> MoveReport:
    """Rewrite the anchors of noted nodes that are found elsewhere and flag the others.

    `added` are the node ids that are new in this run. `committed=False` is the refresh of
    uncommitted edits, which only suggests review instead of marking `stale` (ADR-035).
    The caller commits structure.db, and must not hold a lock on memory.db (`BEGIN IMMEDIATE`)."""
    report = MoveReport()
    records = _load(db, branch)
    if not records:
        return report
    files = db.get_files_map(branch)
    ids = [f"{branch}:{r['path']}::{n[0]}" for r in records for n in r["nodes"]]
    present = db.existing_node_ids(ids)
    anchored = db.anchored_targets([*ids, *(r["path"] for r in records)], branch)
    found = _same_body(db, branch, records, added)
    file_moves = _file_moves(branch, records, found, files)
    gone_status = "stale" if committed else "needs_review"

    def flag(memory_ids: Iterable[str], status: str) -> None:
        (report.stale if status == "stale" else report.needs_review).update(memory_ids)

    keep: list[dict[str, Any]] = []
    for i, rec in enumerate(records):
        path, first_time, unfound = rec["path"], not rec["flagged"], False
        new_path = file_moves.get(i)
        for suffix, _kind, signature, sig_hash, body_hash in rec["nodes"]:
            old_id = f"{branch}:{path}::{suffix}"
            if old_id not in anchored or old_id in present:
                continue
            new_id = found.get((i, suffix))
            changed_status = None
            edited = None  # the node, when only its body changed: cited lines count (ADR-095)
            if new_id is None and new_path is not None:
                # the file moved and this symbol was edited on the way: same name, new code
                row = db.get_node(f"{branch}:{new_path}::{suffix}")
                if row is not None:
                    new_id = row["id"]
                    if suffix != FILE_SUFFIX and row["signature_hash"] != sig_hash:
                        changed_status = gone_status
                    elif row["body_hash"] != body_hash:
                        edited = row
            if new_id is not None and path in files and _still_in_file(repo_root, path, signature):
                new_id = None
            if new_id is None:
                unfound = True
                if first_time:
                    flag(db.mark_memories_for_node(old_id, gone_status), gone_status)
                continue
            report.moved.update(db.move_anchor(old_id, new_id))
            if edited is not None and first_time:
                flag(flag_changed_body(db, new_id, edited["start_line"], edited["end_line"]), "needs_review")
            if changed_status and first_time:
                flag(db.mark_memories_for_node(new_id, changed_status), changed_status)
        if path in anchored and path not in files:
            if new_path is not None:
                report.moved.update(db.move_anchor(path, new_path, branch=branch))
            else:
                unfound = True
                if first_time:
                    flag(db.mark_memories_for_node(path, gone_status, branch=branch), gone_status)
        if unfound:
            keep.append({**rec, "flagged": True})
    _save(db, branch, keep)
    return report
