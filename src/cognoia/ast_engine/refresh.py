"""Keep the graph in step with uncommitted edits, without embeddings (ADR-035).

The full index runs from Git hooks, so during a long session nothing is reindexed until a
commit: real use (previdIA, 3 h without committing) left 9 edited files with old line
ranges and a new module missing from the graph, and the tools answered as if all was fresh.

Before each graph query, files that differ from what is stored are re-extracted (AST nodes,
line ranges, FTS and edges, in milliseconds). Embeddings are left for the next real index:
these files are stored with a `lite:` hash prefix, so the next `cognoia index` never sees a
match and reprocesses them in full. Files that could not be refreshed (indexer running,
too many changes, extraction error) are reported as stale so the caller can warn.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from cognoia.ast_engine.detect import DiscoveredFile, compute_sha256_bytes, discover_single_file
from cognoia.ast_engine.extract import extract_file
from cognoia.ast_engine.moves import note_removed, settle_removed
from cognoia.ast_engine.records import RawEdgeRef
from cognoia.ast_engine.resolve import link_queries, resolve_raw_edges
from cognoia.config import CognoiaConfig, load_ignore_spec
from cognoia.git_bridge.diff import get_commit_diff, get_working_dirty_paths, open_repository
from cognoia.memory_engine.citations import flag_changed_body
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput, CognoiaDB

LITE_PREFIX = "lite:"
MAX_LITE_FILES = 40  # more than this is a branch switch or a big merge: the real index's job
_LOCK_MAX_AGE = 2 * 3600  # same rule as the Git hook: an older lock is from a killed run


def _flag_for_review(db: CognoiaDB, changed: list[tuple[CodeNodeInput, bool]]) -> None:
    """Uncommitted edits only *suggest* review: a half-typed file can lose symbols for a moment.

    The full index would mark a memory `stale` when its symbol disappears; here that would
    fire on every syntax error mid-edit, so changed anchors become `needs_review` (missing ones
    too, in `settle_removed`, unless the symbol is found where it moved to). `changed` is
    (node as it is now, whether only its body changed): then cited lines count (ADR-095).
    """
    for node, body_only in changed:
        if body_only:
            flag_changed_body(db, node.id, node.start_line, node.end_line)
        else:
            db.mark_memories_for_node(node.id, "needs_review")


@dataclass
class RefreshResult:
    refreshed: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)  # changed on disk, graph not updated


def _indexer_running(repo_root: Path) -> bool:
    repo = open_repository(repo_root)
    if repo is None:
        return False
    lock = Path(repo.path) / "cognoia-index.lock"
    try:
        return time.time() - lock.stat().st_mtime < _LOCK_MAX_AGE
    except OSError:
        return False


def changed_paths(repo_root: Path, db: CognoiaDB, branch: str, cfg: CognoiaConfig) -> tuple[list, list[str]]:
    """Files whose content differs from the graph: `(discovered_items, deleted_paths)`."""
    state = db.get_index_state(branch)
    if state is None:  # never fully indexed (or interrupted): nothing reliable to compare to
        return [], []
    candidates: set[str] = set()
    deleted: set[str] = set()
    diff = get_commit_diff(repo_root, state["last_commit_sha"], "HEAD")
    if diff is not None:  # commits made where the Git hook did not run
        candidates.update(diff.added)
        candidates.update(diff.modified)
        deleted.update(diff.deleted)
    wt_changed, wt_deleted = get_working_dirty_paths(repo_root)
    candidates.update(wt_changed)
    deleted.update(wt_deleted)

    spec = load_ignore_spec(repo_root, cfg)
    stored = db.get_files_map(branch)
    items = []
    for rel in sorted(candidates - deleted):
        if spec.match_file(rel):
            continue
        item = discover_single_file(repo_root, rel, cfg)
        if item is None:
            if rel in stored:
                deleted.add(rel)
            continue
        prev = stored.get(rel)
        if prev is not None and prev["file_hash"] in (item.file_hash, LITE_PREFIX + item.file_hash):
            continue
        items.append(item)
    return items, sorted(p for p in deleted if p in stored)


def _unchanged_on_disk(item: DiscoveredFile) -> bool:
    try:
        return compute_sha256_bytes(item.abs_path.read_bytes()) == item.file_hash
    except OSError:
        return False


def store_items(db: CognoiaDB, branch: str, items: list) -> tuple[list[str], list[str]]:
    """Extract and store files without embeddings (`lite:` hash, see module doc), resolve
    their edges and commit. Returns `(stored_paths, failed_paths)`; used by the refresh and
    by `cognoia digest`. Raises sqlite3.OperationalError when the database is busy.

    Several agents refresh the same checkout, and each one indexes every dirty file, not only
    its own. Agent B can read a file, agent A rewrites it and stores the new version, and then B
    commits the old one over it: A's next search misses what A just wrote. So the write lock is
    taken first (BEGIN IMMEDIATE), and a file whose content on disk no longer matches what was
    read is not stored (it goes to `failed`, which the refresh reports as stale). Whoever wrote
    it refreshes after writing, waits for this lock, and stores the current version.

    BEGIN IMMEDIATE also locks the attached memory.db, and memories are written through another
    connection: flagging one in here waited 5 s for our own lock and then lost the whole refresh.
    Memories are therefore touched only after the commit (ADR-089)."""

    if not db.struct_conn.in_transaction:
        db.struct_conn.execute("BEGIN IMMEDIATE")
    stored = db.get_files_map(branch)
    raw_edges: list[RawEdgeRef] = []
    direct_edges: list[CodeEdgeInput] = []
    done: list[str] = []
    failed: list[str] = []
    added: set[str] = set()
    changed: list[tuple[CodeNodeInput, bool]] = []
    for item in items:
        try:
            extraction = extract_file(branch, item)
        except Exception:  # noqa: BLE001 - a half-written file must not block the others
            failed.append(item.rel_path)
            continue
        if not _unchanged_on_disk(item):
            failed.append(item.rel_path)
            continue
        prev = stored.get(item.rel_path)
        if prev is not None:
            new_by_id = {n.id: n for n in extraction.nodes}
            old_nodes = db.get_nodes_for_file(int(prev["id"]))
            changed.extend(
                (new_by_id[nid], old["signature_hash"] == new_by_id[nid].signature_hash)
                for nid, old in old_nodes.items()
                if nid in new_by_id
                and (old["signature_hash"], old["body_hash"])
                != (new_by_id[nid].signature_hash, new_by_id[nid].body_hash)
            )
            note_removed(
                db, branch, item.rel_path, {k: v for k, v in old_nodes.items() if k not in new_by_id}
            )
            added.update(new_by_id.keys() - old_nodes.keys())
        else:
            added.update(n.id for n in extraction.nodes)
        file_id = db.upsert_file(
            branch=branch,
            path=item.rel_path,
            file_hash=LITE_PREFIX + item.file_hash,
            kind=item.kind,
            language=item.language,
        )
        db.replace_file_nodes(file_id, extraction.nodes)
        db.replace_data_refs(file_id, extraction.data_refs)
        raw_edges.extend(extraction.raw_edges)
        direct_edges.extend(extraction.direct_edges)
        done.append(item.rel_path)
    if direct_edges:
        db.upsert_edges(direct_edges)
    if raw_edges:
        db.upsert_edges(resolve_raw_edges(db, branch, raw_edges))
    if done:
        link_queries(db, branch)
    db.commit_structure()
    _flag_for_review(db, changed)
    settle_removed(db, branch, db.repo_root, added=added, committed=False)
    db.commit_structure()
    return done, failed


def refresh_working_tree(repo_root: Path, db: CognoiaDB, branch: str, cfg: CognoiaConfig) -> RefreshResult:
    """Re-extract files edited since the last index so line ranges and symbols are current."""

    result = RefreshResult()
    try:
        items, deleted = changed_paths(repo_root, db, branch, cfg)
    except Exception:  # noqa: BLE001 - a query must never fail because of the refresh
        return result
    if not items and not deleted:
        return result
    if len(items) + len(deleted) > MAX_LITE_FILES or _indexer_running(repo_root):
        result.stale = sorted({i.rel_path for i in items} | set(deleted))
        return result

    try:
        stored = db.get_files_map(branch)
        for rel in deleted:
            if rel in stored:
                note_removed(db, branch, rel, db.get_nodes_for_file(int(stored[rel]["id"])))
            db.delete_file(branch, rel)
            result.deleted.append(rel)
        refreshed, failed = store_items(db, branch, items)
        result.refreshed.extend(refreshed)
        result.stale.extend(failed)
    except sqlite3.OperationalError:  # database busy (an index is writing): try next query
        db.struct_conn.rollback()
        return RefreshResult(stale=sorted({i.rel_path for i in items} | set(deleted)))
    return result
