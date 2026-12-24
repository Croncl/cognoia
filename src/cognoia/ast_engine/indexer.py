"""Repository indexer orchestrating Git diff, AST extraction, edges, and staleness."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from pathlib import Path

from cognoia.ast_engine.data_refs import DATA_REFS_VERSION
from cognoia.ast_engine.detect import (
    DiscoveredFile,
    discover_files,
    discover_single_file,
    in_nested_repo,
)
from cognoia.ast_engine.extract import extract_file
from cognoia.ast_engine.graph_ops import compute_and_store_metrics
from cognoia.ast_engine.moves import note_removed, settle_removed
from cognoia.ast_engine.records import FileExtraction, RawEdgeRef
from cognoia.ast_engine.refresh import LITE_PREFIX
from cognoia.ast_engine.resolve import link_queries, resolve_raw_edges
from cognoia.ast_engine.staleness import evaluate_file_staleness
from cognoia.config import CognoiaConfig, load_config, load_ignore_spec
from cognoia.git_bridge.diff import (
    get_commit_diff,
    get_git_context,
    get_working_dirty_paths,
    list_known_branches,
)
from cognoia.memory_engine.embeddings import EmbedderProtocol, get_embedder, vector_model_id
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput, CognoiaDB

# Nodes encoded (and written) per embedder call; bounds peak RAM on large repositories.
EMBED_CHUNK = 512
# Files written per transaction while storing the graph: one transaction for a whole kernel
# grew a 1.9 GB WAL that a crash threw away.
WRITE_CHUNK = 500

# Parsing is CPU-bound and independent per file: above this many files it runs in worker
# processes, while database writes stay in this process in the original order.
PARALLEL_MIN_FILES = 200


def index_workers() -> int:
    """Worker processes for extraction: $COGNOIA_INDEX_WORKERS, else CPUs - 1 (at most 8)."""
    env = os.environ.get("COGNOIA_INDEX_WORKERS", "").strip()
    if env.isdigit():
        return max(1, int(env))
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def extract_many(branch: str, items: list[DiscoveredFile]) -> Iterator[tuple[DiscoveredFile, FileExtraction]]:
    """Extractions in the order of `items`, in parallel when there are many files.

    A pool that cannot start or dies (no fork/forkserver, a worker killed by the OOM killer)
    falls back to extracting the remaining files here, so indexing never fails for that.
    """
    workers = index_workers()
    if workers <= 1 or len(items) < PARALLEL_MIN_FILES:
        for item in items:
            yield item, extract_file(branch, item)
        return
    done = 0
    try:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for extraction in pool.map(extract_file, [branch] * len(items), items, chunksize=16):
                yield items[done], extraction
                done += 1
    except (BrokenProcessPool, OSError, RuntimeError):
        # RuntimeError: a script without `if __name__ == "__main__"` cannot start a forkserver pool
        for item in items[done:]:
            yield item, extract_file(branch, item)


EMBED_TEXT_CHARS = 1500


def code_embedding_text(name: str, signature: str | None, content: str | None) -> str:
    """The exact text a code node is encoded from."""
    return f"{name} {signature or ''}\n{(content or '')[:EMBED_TEXT_CHARS]}"


def vector_candidates(nodes: Iterable[CodeNodeInput]) -> list[tuple[str, str, str | None, str]]:
    """`(id, name, signature, text)` for `embed_code_nodes`, cut where the encoded text is cut.

    Holding whole nodes instead kept the body of every symbol in memory until the end of the
    run (most of the 11 GB peak on the Linux kernel, ADR-070).
    """
    return [
        (n.id, n.name, n.signature, (n.content_for_fts or (n.signature or n.name))[:EMBED_TEXT_CHARS])
        for n in nodes
    ]


def vector_key(text: str, cfg: CognoiaConfig) -> str:
    """Same text, model, backend and dimension give the same vectors (ADR-052, ADR-067)."""
    raw = f"{vector_model_id(cfg)}\0{text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _backfill_vec_keys(db: CognoiaDB, cfg: CognoiaConfig) -> None:
    """Give a key to vectors stored before ADR-052, once, from the text they were made of.
    Only branches whose last run finished: an interrupted run may have new text over old
    vectors (`replace_file_nodes` keeps them), and that pair must never be trusted."""
    for b in db.list_indexed_branches():
        if db.get_index_state(b) is None or db.get_meta(f"vec_pending:{b}") is not None:
            continue
        for node_id, name, signature, fts_text in db.code_vectors_without_key(b):
            if fts_text == (signature or name):
                # FTS falls back to the signature/name for a node with no content, and the old
                # vector was made without it: unsure which text it came from, so re-encode
                continue
            db.set_vec_key(node_id, vector_key(code_embedding_text(name, signature, fts_text), cfg))
    db.commit_structure()


@dataclass
class IndexSummary:
    branch: str
    commit_sha: str
    files_indexed: int
    files_skipped: int
    files_deleted: int
    nodes_total: int
    edges_total: int
    stale_triggered: int
    needs_review_triggered: int
    memories_moved: int = 0  # memories whose anchor followed code that moved (ADR-089)
    memories_backfilled: int = 0
    branches_pruned: list[str] = field(default_factory=list)
    rebuilt_for_new_format: bool = False
    vectors_reused: int = 0


# Bump whenever extraction/discovery rules change in a way that existing indexes miss
# (e.g. 2: notebooks judged by cell source, not file size). An index built with another
# version is rebuilt automatically on the next run, so nobody has to remember `--full`.
INDEX_FORMAT_VERSION = "2"

# Bump when only the rules that link calls change (2: receiver types, ADR-090). Edges are then
# resolved again for every file, but nodes and vectors stay: seconds instead of a full rebuild.
EDGE_RULES_VERSION = "2"


def find_stale_branches(db: CognoiaDB, repo_root: Path, current_branch: str) -> list[str]:
    """Indexed branches that no longer exist locally nor on any remote.

    The current branch is always kept. Outside Git nothing is considered stale.
    """
    known = list_known_branches(repo_root)
    if known is None:
        return []
    known.add(current_branch)
    return [b for b in db.list_indexed_branches() if b not in known]


def prune_stale_branches(db: CognoiaDB, repo_root: Path, current_branch: str) -> list[str]:
    """Drop the structural graph (nodes, edges, search and vector rows) of deleted branches.

    Only `structure.db` (a rebuildable cache) is touched; memories are never removed.
    """
    stale = find_stale_branches(db, repo_root, current_branch)
    for branch in stale:
        db.clear_branch_structure(branch)
    return stale




def _node_ids(db: CognoiaDB, file_row: sqlite3.Row) -> set[str]:
    rows = db.struct_conn.execute("SELECT id FROM code_nodes WHERE file_id = ?", (int(file_row["id"]),))
    return {r[0] for r in rows}


def _files_pointing_at(db: CognoiaDB, node_ids: list[str] | set[str]) -> set[str]:
    """Paths of the files whose symbols have an edge into `node_ids`."""
    ids = sorted(node_ids)
    paths: set[str] = set()
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        marks = ",".join("?" for _ in chunk)
        rows = db.struct_conn.execute(
            f"""
            SELECT DISTINCT f.path FROM code_edges e
            JOIN code_nodes n ON n.id = e.src_id JOIN files f ON f.id = n.file_id
            WHERE e.dst_id IN ({marks})
            """,
            chunk,
        ).fetchall()
        paths.update(r[0] for r in rows)
    return paths



def embed_code_nodes(
    db: CognoiaDB,
    cfg: CognoiaConfig,
    embedder: EmbedderProtocol,
    candidates: list[tuple[str, str, str | None, str]],
    *,
    on_chunk: Callable[[int, int], None] | None = None,
) -> int:
    """Store vectors for `(id, name, signature, text)` candidates; return how many were reused.

    A node whose text key is unchanged keeps its vectors, one with a donor of the same key gets
    a copy (ADR-052); the rest is encoded in chunks committed one by one, so an interrupted run
    keeps what it did and the next one resumes from the keys.
    """
    dim = cfg.embedding_dim
    reused = 0
    to_encode: list[tuple[str, str, str]] = []
    stored = db.get_vec_keys([c[0] for c in candidates])
    for node_id, name, signature, content in candidates:
        text = code_embedding_text(name, signature, content)
        key = vector_key(text, cfg)
        if stored.get(node_id) == key and db.has_code_vectors(node_id, dim):
            reused += 1
        elif any(db.copy_code_vectors(d, node_id, dim) for d in db.vec_key_donors(key, node_id)):
            db.set_vec_key(node_id, key)
            reused += 1
        else:
            to_encode.append((node_id, text, key))
    # Never hold the write lock while the model loads or encodes (tens of seconds on the CPU):
    # `remember` from the agent would fail with "database is locked" after busy_timeout.
    db.commit_structure()
    # Encode and store in chunks so memory stays flat however large the repository is.
    for start in range(0, len(to_encode), EMBED_CHUNK):
        chunk = to_encode[start : start + EMBED_CHUNK]
        encoded = embedder.encode_code([text for _, text, _ in chunk])
        for (node_id, _, key), dense_vec, sparse_vec in zip(chunk, encoded.dense, encoded.sparse, strict=True):
            if sparse_vec:
                db.upsert_sparse_vector(node_id, "code", sparse_vec)
            if db.vec_loaded and dense_vec:
                db.upsert_code_dense(node_id, dense_vec)
            if sparse_vec and (dense_vec or not db.vec_loaded):
                db.set_vec_key(node_id, key)
        db.commit_structure()
        if on_chunk is not None:
            on_chunk(start + len(chunk), len(to_encode))
    return reused


def index_repository(
    repo_root: Path,
    *,
    full: bool = False,
    enable_vec: bool | None = None,
    cfg: CognoiaConfig | None = None,
    embedder: EmbedderProtocol | None = None,
) -> IndexSummary:
    """Index repository AST into `structure.db` and update staleness in `memory.db`."""
    root = repo_root.resolve()
    active_cfg = cfg or load_config(root)
    git_ctx = get_git_context(root)
    branch = git_ctx.branch

    with CognoiaDB(root, config=active_cfg, enable_vec=enable_vec) as db:
        pruned = prune_stale_branches(db, root, branch)
        format_changed = db.get_meta("index_format") not in (None, INDEX_FORMAT_VERSION)
        if format_changed:
            # every branch graph was built with old rules: drop them, rebuild the current one
            for other in db.list_indexed_branches():
                db.clear_branch_structure(other)
            full = True
        if full:
            db.clear_branch_structure(branch)

        existing_files = db.get_files_map(branch)
        index_state = db.get_index_state(branch)
        vec_on = enable_vec if enable_vec is not None else active_cfg.vec_enabled
        if vec_on and not full:
            _backfill_vec_keys(db, active_cfg)

        to_process: list[DiscoveredFile] = []
        resumed: list[DiscoveredFile] = []  # written by an interrupted run: edges only
        to_delete: set[str] = set()
        skipped = 0

        if not full and index_state is not None and git_ctx.is_git:
            # Incremental path using pygit2 commit diff + working tree dirty paths
            candidate_paths: set[str] = set()
            commit_diff = get_commit_diff(root, index_state["last_commit_sha"], "HEAD")
            if commit_diff is not None:
                candidate_paths.update(commit_diff.added)
                candidate_paths.update(commit_diff.modified)
                to_delete.update(commit_diff.deleted)
            else:
                # Fallback to full scan if commit history diverged/rebased
                candidate_paths = {f.rel_path for f in discover_files(root, active_cfg)}

            wt_changed, wt_deleted = get_working_dirty_paths(root)
            candidate_paths.update(wt_changed)
            to_delete.update(wt_deleted)
            # Files a query refreshed without embeddings (ADR-035) must get them now, even if
            # their edit was reverted or committed in a way the diff above does not show.
            candidate_paths.update(
                path for path, row in existing_files.items()
                if str(row["file_hash"]).startswith(LITE_PREFIX)
            )

            # Graphs indexed before nested checkouts were skipped (`.claude/worktrees/<name>`):
            # drop them here, since no diff will ever name those files.
            nested_cache: dict[Path, bool] = {}
            to_delete.update(p for p in existing_files if in_nested_repo(root, p, nested_cache))

            # Git reports untracked files the repo does not ignore (`.cognoia/session_state.json`,
            # a `.venv/` without .gitignore): the config's ignore patterns apply here too.
            ignore = load_ignore_spec(root, active_cfg)
            for rel_path in sorted(candidate_paths):
                item = None if ignore.match_file(rel_path) else discover_single_file(root, rel_path, active_cfg)
                if item is None:
                    if rel_path in existing_files:
                        to_delete.add(rel_path)
                    continue
                prev = existing_files.get(rel_path)
                if prev is not None and prev["file_hash"] == item.file_hash:
                    skipped += 1
                    continue
                to_process.append(item)
        else:
            # Full scan with hash-based skipping when not `--full`
            current_files = discover_files(root, active_cfg)
            current_paths = {f.rel_path for f in current_files}
            to_delete = set(existing_files.keys()) - current_paths

            # No index_state means the last run never finished (killed while writing the graph
            # or resolving edges). Files are committed in whole chunks, so a stored hash that
            # matches still proves the file's nodes, search rows and data refs were written;
            # only its edges and metrics, built at the end, may be missing. Such a file is
            # extracted again for its edges and vector candidates but not rewritten (ADR-068, ADR-070).
            trust_hashes = not full and index_state is not None
            for item in current_files:
                prev = existing_files.get(item.rel_path)
                if not full and prev is not None and prev["file_hash"] == item.file_hash:
                    skipped += 1
                    if not trust_hashes:
                        resumed.append(item)
                    continue
                to_process.append(item)

        stale_ids: list[str] = []
        needs_review_ids: list[str] = []

        # Edges into a symbol that goes away are dropped with it (ON DELETE CASCADE); the
        # files they came from must be re-resolved, or a moved symbol or a file that left
        # the index (a nested worktree copy) leaves their calls pointing nowhere for good.
        relink: set[str] = set()
        if to_process or to_delete:
            # Files are committed in chunks below; if this run dies before the graph is complete,
            # the missing index_state makes the next run skip the files already written and
            # extract them again only for their edges (ADR-070).
            db.clear_index_state(branch)
            db.commit_structure()
        for rel_path in sorted(to_delete):
            if rel_path in existing_files:
                relink |= _files_pointing_at(db, _node_ids(db, existing_files[rel_path]))
                note_removed(db, branch, rel_path, db.get_nodes_for_file(int(existing_files[rel_path]["id"])))
            db.delete_file(branch, rel_path)

        new_ids: set[str] = set()  # symbols this run adds: where moved code can be found
        all_raw_edges: list[RawEdgeRef] = []
        all_direct_edges: list[CodeEdgeInput] = []
        # vector candidates, only when vectors are on: a graph-only run needs none of this text
        candidates: list[tuple[str, str, str | None, str]] = []

        resumed_paths = {item.rel_path for item in resumed}
        refs_outdated = db.get_meta(f"data_refs:{branch}") != DATA_REFS_VERSION
        for done, (item, extraction) in enumerate(extract_many(branch, to_process + resumed), start=1):
            if item.rel_path in resumed_paths:
                if refs_outdated:
                    # the crash may have come before the backfill below: a resumed file can still
                    # hold an older scanner's refs, and the version is recorded at the end (ADR-070)
                    file_id = int(existing_files[item.rel_path]["id"])
                    db.replace_data_refs(file_id, extraction.data_refs)
                    db.add_missing_nodes(file_id, extraction.nodes)
                if vec_on:  # those already encoded keep their vectors by key
                    candidates += vector_candidates(extraction.nodes)
                all_raw_edges.extend(extraction.raw_edges)
                all_direct_edges.extend(extraction.direct_edges)
                continue
            if done % WRITE_CHUNK == 0:
                db.commit_structure()
            prev_file = existing_files.get(item.rel_path)
            if prev_file is not None:
                report = evaluate_file_staleness(db, int(prev_file["id"]), extraction.nodes)
                stale_ids.extend(report.stale_memory_ids)
                needs_review_ids.extend(report.needs_review_memory_ids)
                note_removed(db, branch, item.rel_path, report.removed)

            if prev_file is not None:
                old_ids = _node_ids(db, prev_file)
                gone = old_ids - {n.id for n in extraction.nodes}
                relink |= _files_pointing_at(db, gone)
                db.drop_unkeyed_code_vectors(old_ids)
                new_ids.update(n.id for n in extraction.nodes if n.id not in old_ids)
            elif existing_files:  # a first index has nothing that could have moved
                new_ids.update(n.id for n in extraction.nodes)

            file_id = db.upsert_file(
                branch=branch,
                path=item.rel_path,
                file_hash=item.file_hash,
                kind=item.kind,
                language=item.language,
            )
            db.replace_file_nodes(file_id, extraction.nodes)
            db.replace_data_refs(file_id, extraction.data_refs)
            if vec_on:
                candidates += vector_candidates(extraction.nodes)
            all_raw_edges.extend(extraction.raw_edges)
            all_direct_edges.extend(extraction.direct_edges)

        # Every node of this run is stored: anchors on code that moved follow it (ADR-089)
        moves = settle_removed(db, branch, root, added=new_ids)
        stale_ids.extend(moves.stale)
        needs_review_ids.extend(moves.needs_review)

        # Only their edges are rebuilt: nodes, hashes and embeddings of these files stay.
        relink -= {item.rel_path for item in to_process} | resumed_paths | to_delete
        rules_key = f"edge_rules:{branch}"
        rules_changed = db.get_meta(rules_key) != EDGE_RULES_VERSION
        if rules_changed:
            relink |= {p for p, row in db.get_files_map(branch).items() if row["kind"] in ("code", "notebook")}
            relink -= {item.rel_path for item in to_process} | resumed_paths
        dependents = [discover_single_file(root, rel_path, active_cfg) for rel_path in sorted(relink)]
        for _, extraction in extract_many(branch, [d for d in dependents if d is not None]):
            all_raw_edges.extend(extraction.raw_edges)
        if rules_changed:
            db.delete_call_edges(branch)

        # Files indexed before the data/AI scanner (or an older one) get their references once,
        # without a reindex: only the table nodes it adds (CREATE TABLE in code) are new.
        if db.get_meta(f"data_refs:{branch}") != DATA_REFS_VERSION:
            done = {item.rel_path for item in to_process} | resumed_paths | to_delete
            for rel_path, row in db.get_files_map(branch).items():
                if rel_path in done or row["kind"] not in ("code", "schema", "config", "notebook"):
                    continue
                current = discover_single_file(root, rel_path, active_cfg)
                if current is None:
                    continue
                extraction = extract_file(branch, current)
                db.replace_data_refs(int(row["id"]), extraction.data_refs)
                added = db.add_missing_nodes(int(row["id"]), extraction.nodes)
                added_ids = {n.id for n in added}
                if vec_on:
                    candidates += vector_candidates(added)
                all_raw_edges.extend(e for e in extraction.raw_edges if e.src_id in added_ids)

        db.commit_structure()

        # ---- Phase 1: the graph (ADR-053). Edges, data links and metrics come before the
        # vectors, so the graph and the lexical search are complete and usable in seconds,
        # even on a large repository whose embeddings take minutes on the CPU.
        if all_direct_edges:
            db.upsert_edges(all_direct_edges)
        if all_raw_edges:
            resolved = resolve_raw_edges(db, branch, all_raw_edges)
            db.upsert_edges(resolved)

        # Code that reads or writes a table points at it (QUERIES), from the stored data refs
        link_queries(db, branch)

        db.commit_structure()
        compute_and_store_metrics(db, branch)
        pending_key = f"vec_pending:{branch}"
        vectors_were_pending = db.get_meta(pending_key) is not None
        if vec_on and candidates:
            # set before index_state: if phase 2 dies, the next run (which then sees no changed
            # file) still knows some nodes have no vectors yet
            db.set_meta(pending_key, git_ctx.head_sha)
        db.set_index_state(branch, git_ctx.head_sha)
        db.set_meta("index_format", INDEX_FORMAT_VERSION)
        db.set_meta(f"data_refs:{branch}", DATA_REFS_VERSION)
        db.set_meta(rules_key, EDGE_RULES_VERSION)
        db.commit_structure()

        # ---- Phase 2: vectors. Only text that was never encoded is encoded (ADR-052): a symbol
        # whose text did not change keeps its vectors; one that moved, or exists the same in
        # another branch, gets a copy. Editing one function no longer re-encodes its whole file.
        active_embedder = (
            embedder
            if embedder is not None
            else (get_embedder(active_cfg) if vec_on else None)
        )
        reused_vectors = 0
        model_id = vector_model_id(active_cfg)
        if vec_on and active_embedder is not None and embedder is None:
            # Vectors made by another backend or model live in another space: drop them all and
            # re-encode this branch; other branches re-encode when they are indexed (ADR-067).
            # A database from before the meta existed was made with FlagEmbedding.
            stored_model = db.get_meta("vec_model") or f"{active_cfg.embedding_model}\0{active_cfg.embedding_dim}"
            if stored_model != model_id:
                db.clear_all_vectors()
                for other in db.list_indexed_branches():
                    db.set_meta(f"vec_pending:{other}", "model-changed")
                db.set_meta("vec_model", model_id)
                db.commit_structure()
                vectors_were_pending = True
            elif db.get_meta("vec_model") is None:
                db.set_meta("vec_model", model_id)
        if vectors_were_pending and vec_on:
            # an earlier run stopped in this phase: every node of the branch is a candidate
            # (those already done are skipped by their key)
            seen = {c[0] for c in candidates}
            candidates += [c for c in db.code_texts_for_branch(branch) if c[0] not in seen]
        if active_embedder is not None and candidates:
            reused_vectors = embed_code_nodes(db, active_cfg, active_embedder, candidates)
        if to_process or to_delete:
            db.prune_orphan_code_vectors()
            db.commit_structure()  # before any encoding below: no write lock held while encoding

        # Backfill dense embeddings for existing memories when transitioning from --no-vec or dim change
        memories_backfilled = 0
        if active_embedder is not None and db.vec_loaded:
            missing_mems = db.get_memories_missing_dense_vec()
            if missing_mems:
                for start in range(0, len(missing_mems), EMBED_CHUNK):
                    chunk_mems = missing_mems[start : start + EMBED_CHUNK]
                    mem_vecs = active_embedder.encode_memories([f"{m.title}\n{m.body}" for m in chunk_mems])
                    for mem_rec, mem_vec in zip(chunk_mems, mem_vecs, strict=True):
                        db.upsert_memory_dense(mem_rec.id, mem_vec)
                    db.commit_structure()
                memories_backfilled = len(missing_mems)
        if active_embedder is not None:
            db.delete_meta(pending_key)
        db.commit_structure()

        totals = db.stats(branch=branch)
        return IndexSummary(
            branch=branch,
            commit_sha=git_ctx.head_sha,
            files_indexed=len(to_process),
            files_skipped=skipped,
            files_deleted=len(to_delete),
            nodes_total=totals["nodes"],
            edges_total=totals["edges"],
            stale_triggered=len(set(stale_ids)),
            needs_review_triggered=len(set(needs_review_ids)),
            memories_moved=len(moves.moved),
            memories_backfilled=memories_backfilled,
            branches_pruned=pruned,
            rebuilt_for_new_format=format_changed,
            vectors_reused=reused_vectors,
        )
