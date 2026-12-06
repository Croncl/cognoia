"""Repository indexer orchestrating Git diff, AST extraction, edges, and staleness."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from syngraph.ast_engine.detect import DiscoveredFile, discover_files, discover_single_file
from syngraph.ast_engine.extract import RawEdgeRef, extract_file
from syngraph.ast_engine.graph_ops import compute_and_store_metrics
from syngraph.ast_engine.staleness import evaluate_file_staleness, mark_deleted_nodes_stale
from syngraph.config import SynGraphConfig, load_config
from syngraph.git_bridge.diff import get_commit_diff, get_git_context, get_working_dirty_paths
from syngraph.memory_engine.embeddings import EmbedderProtocol, get_embedder
from syngraph.storage.db import CodeEdgeInput, CodeNodeInput, SynGraphDB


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


def _resolve_raw_edges(
    db: SynGraphDB,
    branch: str,
    raw_edges: list[RawEdgeRef],
) -> list[CodeEdgeInput]:
    """Resolve raw symbol/import names to concrete `code_nodes.id` values in `branch`."""
    all_nodes = db.get_all_nodes(branch)
    by_name: dict[str, list[str]] = {}
    file_by_stem: dict[str, list[str]] = {}

    for row in all_nodes:
        nid = row["id"]
        name = row["name"]
        kind = row["kind"]
        by_name.setdefault(name, []).append(nid)
        if kind == "file":
            rel_path: str = row["file_path"]
            stem = rel_path.rsplit(".", 1)[0].replace("/", ".")
            file_by_stem.setdefault(stem, []).append(nid)
            short_stem = Path(rel_path).stem
            file_by_stem.setdefault(short_stem, []).append(nid)

    resolved: list[CodeEdgeInput] = []
    for ref in raw_edges:
        targets: list[str] = []
        if ref.edge_type == "IMPORTS":
            norm = ref.target_name.lstrip(".").replace("/", ".")
            targets = file_by_stem.get(norm, [])
            if not targets and "." in norm:
                targets = file_by_stem.get(norm.split(".")[-1], [])
        else:
            targets = by_name.get(ref.target_name, [])

        for dst_id in targets:
            if dst_id == ref.src_id:
                continue
            conf = "EXTRACTED" if len(targets) == 1 else "INFERRED"
            resolved.append(
                CodeEdgeInput(
                    src_id=ref.src_id,
                    dst_id=dst_id,
                    edge_type=ref.edge_type,
                    confidence=conf,
                    source=ref.source,
                )
            )
    return resolved


def index_repository(
    repo_root: Path,
    *,
    full: bool = False,
    enable_vec: bool | None = None,
    cfg: SynGraphConfig | None = None,
    embedder: EmbedderProtocol | None = None,
) -> IndexSummary:
    """Index repository AST into `structure.db` and update staleness in `memory.db`."""
    root = repo_root.resolve()
    active_cfg = cfg or load_config(root)
    git_ctx = get_git_context(root)
    branch = git_ctx.branch

    with SynGraphDB(root, config=active_cfg, enable_vec=enable_vec) as db:
        if full:
            db.clear_branch_structure(branch)

        existing_files = db.get_files_map(branch)
        index_state = db.get_index_state(branch)

        to_process: list[DiscoveredFile] = []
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

            for rel_path in sorted(candidate_paths):
                item = discover_single_file(root, rel_path, active_cfg)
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

            for item in current_files:
                prev = existing_files.get(item.rel_path)
                if not full and prev is not None and prev["file_hash"] == item.file_hash:
                    skipped += 1
                    continue
                to_process.append(item)

        stale_ids: list[str] = []
        needs_review_ids: list[str] = []

        for rel_path in sorted(to_delete):
            deleted_node_ids = db.delete_file(branch, rel_path)
            stale_ids.extend(mark_deleted_nodes_stale(db, deleted_node_ids))

        all_raw_edges: list[RawEdgeRef] = []
        all_direct_edges: list[CodeEdgeInput] = []
        indexed_nodes: list[CodeNodeInput] = []

        for item in to_process:
            extraction = extract_file(branch, item)
            prev_file = existing_files.get(item.rel_path)
            if prev_file is not None:
                report = evaluate_file_staleness(db, int(prev_file["id"]), extraction.nodes)
                stale_ids.extend(report.stale_memory_ids)
                needs_review_ids.extend(report.needs_review_memory_ids)

            file_id = db.upsert_file(
                branch=branch,
                path=item.rel_path,
                file_hash=item.file_hash,
                kind=item.kind,
                language=item.language,
            )
            db.replace_file_nodes(file_id, extraction.nodes)
            indexed_nodes.extend(extraction.nodes)
            all_raw_edges.extend(extraction.raw_edges)
            all_direct_edges.extend(extraction.direct_edges)

        db.commit_structure()

        # Generate local dense + sparse embeddings for indexed code nodes if embedder is active
        active_embedder = (
            embedder
            if embedder is not None
            else (get_embedder(active_cfg) if (enable_vec if enable_vec is not None else active_cfg.vec_enabled) else None)
        )
        if active_embedder is not None and indexed_nodes:
            texts = [f"{n.name} {n.signature or ''}\n{n.content_for_fts[:1500]}" for n in indexed_nodes]
            encoded = active_embedder.encode_code(texts)
            for node, dense_vec, sparse_vec in zip(
                indexed_nodes, encoded.dense, encoded.sparse, strict=True
            ):
                if sparse_vec:
                    db.upsert_sparse_vector(node.id, "code", sparse_vec)
                if db.vec_loaded and dense_vec:
                    db.upsert_code_dense(node.id, dense_vec)
            db.commit_structure()

        if all_direct_edges:
            db.upsert_edges(all_direct_edges)
        if all_raw_edges:
            resolved = _resolve_raw_edges(db, branch, all_raw_edges)
            db.upsert_edges(resolved)

        # Link code nodes to SQL tables via QUERIES edges when code mentions known table names
        table_nodes = [n for n in db.get_all_nodes(branch) if n["kind"] == "table"]
        if table_nodes:
            table_by_name = {t["name"]: t["id"] for t in table_nodes}
            fts_rows = db.struct_conn.execute(
                "SELECT entity_id, content FROM search_fts WHERE entity_type = 'code'"
            ).fetchall()
            query_edges: list[CodeEdgeInput] = []
            for fts_r in fts_rows:
                eid = fts_r["entity_id"]
                if not eid.startswith(f"{branch}:") or "::" not in eid:
                    continue
                content = fts_r["content"] or ""
                for tbl_name, tbl_id in table_by_name.items():
                    if eid != tbl_id and tbl_name in content:
                        query_edges.append(
                            CodeEdgeInput(
                                src_id=eid,
                                dst_id=tbl_id,
                                edge_type="QUERIES",
                                confidence="INFERRED",
                                source="ast",
                            )
                        )
            if query_edges:
                db.upsert_edges(query_edges)

        db.commit_structure()
        compute_and_store_metrics(db, branch)
        db.set_index_state(branch, git_ctx.head_sha)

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
        )
