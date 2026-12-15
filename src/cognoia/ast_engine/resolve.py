"""Turn the raw references found by extraction (calls, imports, inheritance) into graph edges.

Used by the full/incremental indexer and by the live refresh before each query.
"""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path, PurePosixPath

from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.records import RawEdgeRef
from cognoia.storage.db import CodeEdgeInput, CognoiaDB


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


# C/C++ (ADR-056): `#include` names a path, not a module, and a call reaches its target by
# name only; these narrow the guess.
_C_IMPL_EXT = (".c", ".cc", ".cpp", ".cxx")
_C_HEADER_EXT = (".h", ".hh", ".hpp", ".hxx")
_STATIC_RE = re.compile(r"\bstatic\b")


def _common_dirs(a: str, b: str) -> int:
    """Leading folders two paths share."""
    n = 0
    for x, y in zip(a.split("/")[:-1], b.split("/")[:-1], strict=False):
        if x != y:
            break
        n += 1
    return n


def _nearest(src_file: str, paths: list[str]) -> list[str]:
    best = max(_common_dirs(src_file, p) for p in paths)
    return [p for p in paths if _common_dirs(src_file, p) == best]


def _resolve_c_include(src_file: str, target: str, files_by_basename: dict[str, list[str]]) -> list[str]:
    """`#include "x.h"` next to the file, else any file ending in the path (`<linux/x.h>` is
    include/linux/x.h); of several, the nearest to the including file."""
    name = target.strip()
    cands = files_by_basename.get(PurePosixPath(name).name, [])
    if not name or name.startswith("/") or not cands:
        return []
    parts: list[str] = []
    for part in (PurePosixPath(src_file).parent / name).parts:
        if part == "..":
            if not parts:
                break
            parts.pop()
        elif part != ".":
            parts.append(part)
    else:
        if "/".join(parts) in cands:
            return ["/".join(parts)]
    hits = [p for p in cands if p == name or p.endswith("/" + name)]
    return _nearest(src_file, hits) if len(hits) > 1 else hits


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


def resolve_raw_edges(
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
    file_node_by_path: dict[str, str] = {}
    files_by_basename: dict[str, list[str]] = {}
    c_static_impl: set[str] = set()  # `static` functions of .c files: unreachable from other files

    for row in all_nodes:
        nid = row["id"]
        name = row["name"]
        kind = row["kind"]
        rel_path: str = row["file_path"]
        file_path_by_node_id[nid] = rel_path
        kind_by_node_id[nid] = kind
        by_name.setdefault(name, []).append(nid)
        nodes_by_file_and_name.setdefault(rel_path, {}).setdefault(name, []).append(nid)

        if (
            kind in ("function", "method")
            and rel_path.endswith(_C_IMPL_EXT)
            and _STATIC_RE.search((row["signature"] or "").split("(", 1)[0])
        ):
            c_static_impl.add(nid)
        if kind == "file":
            file_node_by_path[rel_path] = nid
            files_by_basename.setdefault(PurePosixPath(rel_path).name, []).append(rel_path)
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
        if _language_family(src_file) == "c":
            targets = [
                file_node_by_path[p] for p in _resolve_c_include(src_file, ref.target_name, files_by_basename)
            ]
        elif ref.exact_module:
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

    # C: including x.h makes the functions of the x.c beside it reachable as if imported.
    for src_file, imps in imported_files_by_src.items():
        if _language_family(src_file) != "c":
            continue
        for header in [h for h in imps if h.endswith(_C_HEADER_EXT)]:
            stem = header.rsplit(".", 1)[0]
            imps.update(stem + ext for ext in _C_IMPL_EXT if stem + ext in file_node_by_path and stem + ext != src_file)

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
            if src_family == "c" and repo_hits:
                # a `static` function of another .c file cannot be called from here; of the
                # rest, the nearest in the tree (same folder, then parent) wins
                repo_hits = [h for h in repo_hits if h not in c_static_impl]
                if len(repo_hits) > 1:
                    near = set(_nearest(src_file, [file_path_by_node_id.get(h, "") for h in repo_hits]))
                    repo_hits = [h for h in repo_hits if file_path_by_node_id.get(h, "") in near]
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


def _table_rank(ref_path: str, table_path: str) -> tuple[int, int, int, int]:
    return (
        table_path != ref_path,  # a table created in the same file
        not table_path.endswith(".sql"),  # then the schema files
        is_test_path(table_path),  # then app code before test fixtures
        len(table_path),
    )


def link_queries(db: CognoiaDB, branch: str) -> int:
    """Rebuild the branch's QUERIES edges from stored data references (ADR-050): the symbol
    holding a `SELECT ... FROM t`, `INSERT INTO t` or `UPDATE t SET` points at the node of
    table `t`. Kept INFERRED: the name is matched, not the database it runs against."""
    db.struct_conn.execute(
        "DELETE FROM code_edges WHERE edge_type = 'QUERIES' AND src_id IN (SELECT id FROM code_nodes WHERE branch = ?)",
        (branch,),
    )
    tables: dict[str, list[tuple[str, str]]] = {}
    for n in db.get_all_nodes(branch):
        if n["kind"] == "table" or (n["kind"] == "interface" and str(n["signature"] or "").startswith("CREATE")):
            tables.setdefault(n["name"], []).append((n["id"], n["file_path"]))
    if not tables:
        return 0
    edges: dict[tuple[str, str], CodeEdgeInput] = {}
    for ref in db.get_data_refs(branch):
        if ref["kind"] != "store" or ref["op"] not in ("read", "write") or ref["name"] not in tables:
            continue
        target = min(tables[ref["name"]], key=lambda t: _table_rank(ref["file_path"], t[1]))[0]
        if target != ref["node_id"]:
            edges[(ref["node_id"], target)] = CodeEdgeInput(
                src_id=ref["node_id"], dst_id=target, edge_type="QUERIES", confidence="INFERRED", source="ast"
            )
    return db.upsert_edges(list(edges.values()))
