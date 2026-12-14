"""Repository indexer orchestrating Git diff, AST extraction, edges, and staleness."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath

from cognoia.ast_engine.detect import (
    DiscoveredFile,
    discover_files,
    discover_single_file,
    in_nested_repo,
)
from cognoia.ast_engine.extract import RawEdgeRef, extract_file
from cognoia.ast_engine.graph_ops import compute_and_store_metrics, is_test_path
from cognoia.ast_engine.refresh import LITE_PREFIX
from cognoia.ast_engine.staleness import evaluate_file_staleness, mark_deleted_nodes_stale
from cognoia.config import CognoiaConfig, load_config, load_ignore_spec
from cognoia.git_bridge.diff import (
    get_commit_diff,
    get_git_context,
    get_working_dirty_paths,
    list_known_branches,
)
from cognoia.memory_engine.embeddings import EmbedderProtocol, get_embedder
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput, CognoiaDB

# Nodes encoded (and written) per embedder call; bounds peak RAM on large repositories.
EMBED_CHUNK = 512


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
    memories_backfilled: int = 0
    branches_pruned: list[str] = field(default_factory=list)
    rebuilt_for_new_format: bool = False
    vectors_reused: int = 0


# Bump whenever extraction/discovery rules change in a way that existing indexes miss
# (e.g. 2: notebooks judged by cell source, not file size). An index built with another
# version is rebuilt automatically on the next run, so nobody has to remember `--full`.
INDEX_FORMAT_VERSION = "2"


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


def _resolve_relative_import(src_file: str, target_name: str) -> str | None:
    """Resolve a relative Python (`.mod`, `..pkg.mod`) or JS (`./mod`, `../mod`) specifier."""
    if not src_file:
        return None
    base_dir = PurePosixPath(src_file).parent

    # JS/TS style: `./utils` or `../shared/api`
    if target_name.startswith(("./", "../")):
        joined = base_dir / target_name
        parts: list[str] = []
        for part in joined.parts:
            if part == ".":
                continue
            if part == "..":
                if not parts:
                    return None
                parts.pop()
            else:
                parts.append(part)
        return "/".join(parts) if parts else None

    # Python style: `.utils` or `..core.db`
    if target_name.startswith("."):
        dots = len(target_name) - len(target_name.lstrip("."))
        rest = target_name[dots:].replace(".", "/")
        cur = base_dir
        for _ in range(dots - 1):
            if str(cur) in ("", "."):
                return None
            cur = cur.parent
        rel_target = (cur / rest) if rest else cur
        return rel_target.as_posix().removeprefix("./")
    return None


_IMPLICIT_THIS_EXTS = (
    ".java", ".kt", ".kts", ".cs", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".h", ".scala", ".swift", ".rb",
)


# Method names that builtin types already have (dict/list/str/file/Path in Python, Array/
# Map/Promise/String in JS, common Java/Go ones). `x.get()` is far more often `dict.get`
# than the one project class that also defines `get`, so on an object of unknown type
# these names never link to a project method.
_BUILTIN_METHOD_NAMES = frozenset(
    ["get", "set", "pop", "append", "extend", "insert", "remove", "clear", "copy", "update", "keys", "values", "items", "setdefault", "add", "discard", "index", "count", "sort", "reverse", "join", "split", "rsplit", "strip", "lstrip", "rstrip", "replace", "format", "startswith", "endswith", "lower", "upper", "encode", "decode", "find", "splitlines", "open", "close", "read", "write", "readline", "readlines", "flush", "seek", "exists", "mkdir", "unlink", "rename", "resolve", "is_file", "is_dir", "glob", "read_text", "write_text", "read_bytes", "write_bytes", "iterdir", "stat", "touch", "match", "search", "sub", "group", "push", "shift", "unshift", "slice", "splice", "map", "filter", "reduce", "forEach", "includes", "indexOf", "some", "every", "then", "catch", "finally", "has", "delete", "toString", "valueOf", "trim", "length", "size", "equals", "hashCode", "send", "emit", "on", "off", "run", "start", "stop", "wait", "cancel", "next", "done", "result", "info", "debug", "warning", "error", "exception", "critical", "log"]
)


# Functions every file can call without importing them (Python builtins, JS globals).
# A bare `open()` is the builtin unless the file defines or imports its own `open`.
_BUILTIN_FUNCTION_NAMES = frozenset(
    ["open", "print", "len", "str", "int", "float", "bool", "bytes", "list", "dict", "set", "tuple", "frozenset", "range", "sorted", "reversed", "min", "max", "sum", "any", "all", "abs", "round", "isinstance", "issubclass", "getattr", "setattr", "hasattr", "delattr", "iter", "next", "map", "filter", "zip", "enumerate", "repr", "format", "id", "type", "super", "vars", "dir", "input", "hash", "callable", "object", "property", "staticmethod", "classmethod", "compile", "eval", "exec", "globals", "locals", "breakpoint", "exit", "quit", "fetch", "require", "setTimeout", "setInterval", "clearTimeout", "clearInterval", "parseInt", "parseFloat", "isNaN", "alert", "structuredClone", "queueMicrotask"]
)


def _imported_module_named(receiver: str, imported_files: set[str]) -> str | None:
    """The imported file that `receiver` names as a module (`registry` -> `pkg/registry.py`,
    `pkg` -> `pkg/__init__.py`), or None when the receiver is an object."""
    name = receiver.rsplit(".", 1)[-1]
    if not name:
        return None
    for path in sorted(imported_files):
        p = PurePosixPath(path)
        stem = p.parent.name if p.stem in ("__init__", "index", "mod") else p.stem
        if stem == name:
            return path
    return None


# Files whose symbols can call each other. A repo-wide guess by bare name must not cross
# families: `parse()` in Ruby is not the `parse` defined in a C or Go file.
_FAMILY_BY_EXT = {
    **dict.fromkeys((".py", ".pyi", ".ipynb"), "python"),
    **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"), "js"),
    **dict.fromkeys((".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh"), "c"),
    **dict.fromkeys((".java", ".kt", ".kts", ".scala"), "jvm"),
    **dict.fromkeys((".sh", ".bash", ".zsh"), "shell"),
}


def _language_family(path: str) -> str:
    ext = Path(path).suffix.lower()
    return _FAMILY_BY_EXT.get(ext, ext)


def _bare_call_reachable(
    ref: RawEdgeRef,
    src_file: str,
    cands: list[str],
    kind_by_node_id: dict[str, str],
    file_path_by_node_id: dict[str, str],
) -> list[str]:
    """`print()` / `open()` never reach `ChatConsole.print`: a bare call only reaches a
    method through an implicit `this` (Java/C++/C#...) inside the method's own file."""
    if not ref.bare:
        return cands
    implicit_this = src_file.endswith(_IMPLICIT_THIS_EXTS)
    return [
        c for c in cands
        if kind_by_node_id.get(c) != "method"
        or (implicit_this and file_path_by_node_id.get(c) == src_file)
    ]


def _resolve_raw_edges(
    db: CognoiaDB,
    branch: str,
    raw_edges: list[RawEdgeRef],
) -> list[CodeEdgeInput]:
    """Resolve raw symbol/import names to concrete `code_nodes.id` values with import scoping."""
    all_nodes = db.get_all_nodes(branch)
    by_name: dict[str, list[str]] = {}
    file_by_stem: dict[str, list[str]] = {}
    file_by_rel_no_ext: dict[str, str] = {}
    file_path_by_node_id: dict[str, str] = {}
    kind_by_node_id: dict[str, str] = {}
    nodes_by_file_and_name: dict[str, dict[str, list[str]]] = {}

    for row in all_nodes:
        nid = row["id"]
        name = row["name"]
        kind = row["kind"]
        rel_path: str = row["file_path"]
        file_path_by_node_id[nid] = rel_path
        kind_by_node_id[nid] = kind
        by_name.setdefault(name, []).append(nid)
        nodes_by_file_and_name.setdefault(rel_path, {}).setdefault(name, []).append(nid)

        if kind == "file":
            rel_no_ext = rel_path.rsplit(".", 1)[0]
            file_by_rel_no_ext[rel_no_ext] = nid
            stem = rel_no_ext.replace("/", ".")
            file_by_stem.setdefault(stem, []).append(nid)
            if stem.startswith("src."):
                file_by_stem.setdefault(stem.removeprefix("src."), []).append(nid)
            short_stem = Path(rel_path).stem
            file_by_stem.setdefault(short_stem, []).append(nid)

    # Seed imported file relationships from already-stored IMPORTS edges
    imported_files_by_src: dict[str, set[str]] = {}
    for edge in db.get_all_edges(branch):
        if edge["edge_type"] == "IMPORTS":
            sf = file_path_by_node_id.get(edge["src_id"])
            df = file_path_by_node_id.get(edge["dst_id"])
            if sf and df:
                imported_files_by_src.setdefault(sf, set()).add(df)

    resolved: list[CodeEdgeInput] = []

    # Pass A: Resolve IMPORTS first so CALLS/INHERITS can prioritize imported files
    non_import_refs: list[RawEdgeRef] = []
    for ref in raw_edges:
        if ref.edge_type != "IMPORTS":
            non_import_refs.append(ref)
            continue

        src_file = ref.src_file or file_path_by_node_id.get(ref.src_id, "")
        targets: list[str] = []
        rel_resolved = _resolve_relative_import(src_file, ref.target_name)
        if ref.exact_module:
            targets = file_by_stem.get(ref.target_name, [])
        elif rel_resolved is not None:
            for cand in (rel_resolved, f"{rel_resolved}/__init__", f"{rel_resolved}/index"):
                if cand in file_by_rel_no_ext:
                    targets.append(file_by_rel_no_ext[cand])
                    break
        else:
            norm = ref.target_name.replace("/", ".")
            targets = file_by_stem.get(norm, [])
            if not targets and "." in norm:
                targets = file_by_stem.get(norm.split(".")[-1], [])

        for dst_id in targets:
            if dst_id == ref.src_id:
                continue
            dst_file = file_path_by_node_id.get(dst_id)
            if src_file and dst_file:
                imported_files_by_src.setdefault(src_file, set()).add(dst_file)
            resolved.append(
                CodeEdgeInput(
                    src_id=ref.src_id,
                    dst_id=dst_id,
                    edge_type="IMPORTS",
                    confidence="EXTRACTED" if len(targets) == 1 else "INFERRED",
                    source=ref.source,
                )
            )

    # Pass B: Resolve CALLS / INHERITS / DOCUMENTS prioritizing same-file & imported modules
    for ref in non_import_refs:
        src_file = ref.src_file or file_path_by_node_id.get(ref.src_id, "")
        targets: list[str] = []
        forced_conf: str | None = None

        reachable = partial(_bare_call_reachable, ref, src_file, kind_by_node_id=kind_by_node_id,
                            file_path_by_node_id=file_path_by_node_id)

        if ref.edge_type in ("CALLS", "INHERITS") and src_file:
            targets = reachable(nodes_by_file_and_name.get(src_file, {}).get(ref.target_name, []))
            if not targets:
                imported_hits: list[str] = []
                for imp_file in imported_files_by_src.get(src_file, set()):
                    imported_hits.extend(
                        nodes_by_file_and_name.get(imp_file, {}).get(ref.target_name, [])
                    )
                targets = reachable(imported_hits)
            if targets:
                forced_conf = "EXTRACTED"
            if targets and ref.on_object:
                module_file = _imported_module_named(
                    ref.receiver, imported_files_by_src.get(src_file, set())
                )
                if module_file is not None:
                    # `registry.build()` with `import registry`: certain, and only that module.
                    targets = [t for t in targets if file_path_by_node_id.get(t) == module_file]
                elif ref.target_name in _BUILTIN_METHOD_NAMES:
                    # Not a module, so an object of unknown type: `sess.get()` is a dict.
                    targets = []
                else:
                    forced_conf = "INFERRED"

        if not targets and ref.on_object:
            # `obj.foo()` on an object of unknown type: only the same file or an imported
            # module counts; `path.write_text()` is not the one `write_text` in the repo.
            continue
        if not targets and ref.bare and ref.target_name in _BUILTIN_FUNCTION_NAMES:
            continue
        if not targets:
            # Repo-wide match by bare name: only a guess (`path.mkdir()` is not the one
            # `mkdir` helper some test defines), so it is never EXTRACTED, never lands in a
            # test file that was not imported, and is dropped for common names.
            src_family = _language_family(src_file) if ref.edge_type != "DOCUMENTS" else ""
            repo_hits = reachable([
                nid for nid in by_name.get(ref.target_name, [])
                if not is_test_path(file_path_by_node_id.get(nid, ""))
                and (not src_family or _language_family(file_path_by_node_id.get(nid, "")) == src_family)
            ])
            if ref.edge_type in ("CALLS", "DOCUMENTS") and len(repo_hits) > 3:
                continue
            targets = repo_hits
            forced_conf = "INFERRED"

        for dst_id in targets:
            if dst_id == ref.src_id:
                continue
            conf = forced_conf or ("EXTRACTED" if len(targets) == 1 else "INFERRED")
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

            # No index_state means the last run never finished (killed while embedding or
            # resolving edges): stored hashes are not proof that edges/vectors exist, so
            # nothing can be skipped.
            trust_hashes = not full and index_state is not None
            for item in current_files:
                prev = existing_files.get(item.rel_path)
                if trust_hashes and prev is not None and prev["file_hash"] == item.file_hash:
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

        if to_process or to_delete:
            # Nodes are committed before embeddings and edges; if this run dies after this
            # point, the missing index_state makes the next run redo everything.
            db.clear_index_state(branch)
        db.commit_structure()

        # Generate local dense + sparse embeddings for indexed code nodes if embedder is active
        active_embedder = (
            embedder
            if embedder is not None
            else (get_embedder(active_cfg) if (enable_vec if enable_vec is not None else active_cfg.vec_enabled) else None)
        )
        reused_vectors = 0
        if active_embedder is not None and indexed_nodes:
            # A new branch is mostly identical to the one it came from: reuse the embeddings
            # of nodes whose file has the same content in another indexed branch, and only
            # encode what actually differs (first checkout of a branch: minutes -> seconds).
            to_encode = []
            current_files = db.get_files_map(branch)
            donors = {b: db.get_files_map(b) for b in db.list_indexed_branches() if b != branch}
            for node in indexed_nodes:
                rest = node.id.split(":", 1)[1]
                path = rest.split("::", 1)[0]
                here = current_files.get(path)
                copied = here is not None and any(
                    files.get(path) is not None
                    and files[path]["file_hash"] == here["file_hash"]
                    and db.copy_code_vectors(f"{other}:{rest}", node.id, active_cfg.embedding_dim)
                    for other, files in donors.items()
                )
                if copied:
                    reused_vectors += 1
                else:
                    to_encode.append(node)
            # Encode and store in chunks so memory stays flat however large the repository is.
            for start in range(0, len(to_encode), EMBED_CHUNK):
                chunk = to_encode[start : start + EMBED_CHUNK]
                texts = [f"{n.name} {n.signature or ''}\n{n.content_for_fts[:1500]}" for n in chunk]
                encoded = active_embedder.encode_code(texts)
                for node, dense_vec, sparse_vec in zip(chunk, encoded.dense, encoded.sparse, strict=True):
                    if sparse_vec:
                        db.upsert_sparse_vector(node.id, "code", sparse_vec)
                    if db.vec_loaded and dense_vec:
                        db.upsert_code_dense(node.id, dense_vec)
                db.commit_structure()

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
                memories_backfilled = len(missing_mems)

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
        db.set_meta("index_format", INDEX_FORMAT_VERSION)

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
            memories_backfilled=memories_backfilled,
            branches_pruned=pruned,
            rebuilt_for_new_format=format_changed,
            vectors_reused=reused_vectors,
        )
