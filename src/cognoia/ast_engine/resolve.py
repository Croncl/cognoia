"""Turn the raw references found by extraction (calls, imports, inheritance) into graph edges.

Used by the full/incremental indexer and by the live refresh before each query.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path, PurePosixPath

from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.py_types import TypeResolver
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


# JS/TS bare specifiers (ADR-057): `@scope/pkg/sub` names a workspace package by its
# package.json `name`, `@/x` a tsconfig `paths` alias. Anything else (`react`) is a dependency
# outside the repo: no edge, rather than a guess by the last segment.
_JS_EXTS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
_JSONC_COMMENT = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)


def _read_jsonc(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        text = _JSONC_COMMENT.sub(lambda m: m.group(1) or "", text)
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _strip_js_ext(spec: str) -> str:
    """`./util.js` in TS ESM code means util.ts: the extension says nothing about the file."""
    for ext in _JS_EXTS:
        if spec.endswith(ext):
            return spec[: -len(ext)]
    return spec


class _JsModuleMap:
    """Workspace packages and tsconfig/jsconfig path aliases of one repository."""

    def __init__(self, repo_root: Path | None, config_paths: list[str]) -> None:
        self.packages: list[tuple[str, str, list[str]]] = []  # (name, dir, entry files)
        self.aliases: list[tuple[str, list[str]]] = []  # (prefix before *, target prefixes)
        if repo_root is None:
            return
        for rel in config_paths:
            data = _read_jsonc(repo_root / rel)
            if data is None:
                continue
            folder = PurePosixPath(rel).parent
            base = "" if str(folder) == "." else f"{folder}/"
            if rel.endswith("package.json"):
                name = data.get("name")
                if isinstance(name, str) and name:
                    entries = [
                        data[k] for k in ("source", "module", "main", "types") if isinstance(data.get(k), str)
                    ]
                    self.packages.append((name, base.rstrip("/"), entries))
                continue
            opts = data.get("compilerOptions") or {}
            paths = opts.get("paths") if isinstance(opts, dict) else None
            if not isinstance(paths, dict):
                continue
            base_url = opts.get("baseUrl") if isinstance(opts.get("baseUrl"), str) else "."
            root = _normalize(f"{base}{base_url}")
            for key, targets in paths.items():
                if not isinstance(targets, list):
                    continue
                outs = [_normalize(f"{root}/{t}".rstrip("*")) for t in targets if isinstance(t, str)]
                self.aliases.append((key, [o for o in outs if o is not None]))
        self.packages.sort(key=lambda p: -len(p[0]))
        self.aliases.sort(key=lambda a: -len(a[0]))

    def candidates(self, spec: str) -> list[str] | None:
        """Paths (no extension) the specifier may name, or None when it names nothing here."""
        for name, folder, entries in self.packages:
            if spec == name or spec.startswith(name + "/"):
                sub = _strip_js_ext(spec[len(name) + 1 :])
                pre = f"{folder}/" if folder else ""
                if sub:
                    return [f"{pre}src/{sub}", f"{pre}{sub}"]
                outs = [f"{pre}src/index", f"{pre}index"]
                for e in entries:
                    norm = _normalize(f"{pre}{e}")
                    if norm:
                        outs.append(_strip_js_ext(norm.removesuffix(".d.ts")))
                return outs
        for key, targets in self.aliases:
            prefix = key.removesuffix("*")
            if spec == key or (key.endswith("*") and prefix and spec.startswith(prefix)):
                rest = _strip_js_ext(spec[len(prefix) :]) if key.endswith("*") else ""
                return [f"{t}/{rest}".strip("/") if rest else t for t in targets]
        return None


def _normalize(path: str) -> str | None:
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


# Rust (ADR-057): `use crate::a::b::C` names a module path from the crate root; `self::`/
# `super::` start from the current module, a workspace crate's name (Cargo.toml) from its src/.
# The longest prefix that is a module file wins; std and outside crates give no edge.
def _rust_module_dir(src_file: str) -> PurePosixPath:
    """Folder that holds the submodules of the module this file defines."""
    p = PurePosixPath(src_file)
    return p.parent if p.name in ("mod.rs", "lib.rs", "main.rs") else p.parent / p.stem


def _rust_crate_src(src_file: str) -> PurePosixPath | None:
    p = PurePosixPath(src_file).parent
    while True:
        if p.name == "src":
            return p
        if str(p) in ("", ".") or p.parent == p:
            return None
        p = p.parent


def _rust_crates(repo_root: Path | None, cargo_paths: list[str]) -> dict[str, PurePosixPath]:
    crates: dict[str, PurePosixPath] = {}
    for rel in cargo_paths if repo_root is not None else []:
        try:
            data = tomllib.loads((repo_root / rel).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        folder = PurePosixPath(rel).parent
        for table in ("package", "lib"):
            name = (data.get(table) or {}).get("name")
            if isinstance(name, str):
                crates[name.replace("-", "_")] = folder / "src"
    return crates


def _resolve_rust_use(
    src_file: str, path: str, file_by_rel_no_ext: dict[str, str], crates: dict[str, PurePosixPath]
) -> str | None:
    segs = [s for s in path.split("::") if s]
    if not segs:
        return None
    head, rest = segs[0], segs[1:]
    base: PurePosixPath | None
    if head == "crate":
        base = _rust_crate_src(src_file)
    elif head == "self":
        base = _rust_module_dir(src_file)
    elif head == "super":
        base = _rust_module_dir(src_file).parent
        while rest and rest[0] == "super":
            base, rest = base.parent, rest[1:]
    elif head in crates:
        base = crates[head]
    else:
        base, rest = _rust_module_dir(src_file), segs  # 2018 paths: a sibling module by name
    if base is None:
        return None
    for i in range(len(rest), -1, -1):
        mod = base.joinpath(*rest[:i]) if i else base
        names = [f"{mod}/lib", f"{mod}/main"] if i == 0 and mod.name == "src" else [str(mod), f"{mod}/mod"]
        for cand in names:
            nid = file_by_rel_no_ext.get(cand.removeprefix("./"))
            if nid is not None:
                return nid
        if i == 0:
            return None
    return None


def _qualifier_type(ref: RawEdgeRef) -> str:
    """`Self::new()` is the type whose impl holds the caller."""
    if ref.type_qualifier != "Self":
        return ref.type_qualifier
    qual = ref.src_id.rsplit("::", 1)[-1]
    return qual.rsplit(".", 1)[0] if "." in qual else ""


def _of_type(reachable: Callable[[list[str]], list[str]], type_name: str, cands: list[str]) -> list[str]:
    """Of the candidates, the methods of `type_name` (`Foo::new` -> `...::Foo.new`)."""
    if not type_name:
        return []
    return [c for c in reachable(cands) if c.rsplit("::", 1)[-1].rsplit(".", 2)[-2:-1] == [type_name]]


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
    ".rs": "rust",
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
    """Resolve raw symbol/import names to concrete `code_nodes.id` values with import scoping.

    Calls left without a target although the graph has a symbol of that name are counted per file
    in `unlinked_calls`, so that "nobody calls it" can be told from "could not tell" (ADR-090).
    """
    by_name: dict[str, list[str]] = {}
    file_by_stem: dict[str, list[str]] = {}
    file_by_rel_no_ext: dict[str, str] = {}
    file_path_by_node_id: dict[str, str] = {}
    kind_by_node_id: dict[str, str] = {}
    nodes_by_file_and_name: dict[str, dict[str, list[str]]] = {}
    file_node_by_path: dict[str, str] = {}
    files_by_basename: dict[str, list[str]] = {}
    rust_dirs: set[str] = set()  # folders holding .rs files: foo.rs + foo/ is a module file
    c_static_impl: set[str] = set()  # `static` functions of .c files: unreachable from other files

    for row in db.iter_all_nodes(branch):  # ~1M rows on a kernel: not held all at once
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
            if rel_path.endswith(".rs"):
                rust_dirs.add(str(PurePosixPath(rel_path).parent) + "/")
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
    for edge in db.iter_all_edges(branch):
        if edge["edge_type"] == "IMPORTS":
            sf = file_path_by_node_id.get(edge["src_id"])
            df = file_path_by_node_id.get(edge["dst_id"])
            if sf and df:
                imported_files_by_src.setdefault(sf, set()).add(df)

    resolved: list[CodeEdgeInput] = []

    # Pass A: Resolve IMPORTS first so CALLS/INHERITS can prioritize imported files
    non_import_refs: list[RawEdgeRef] = []
    js_map: _JsModuleMap | None = None
    rust_crates: dict[str, PurePosixPath] | None = None
    for ref in raw_edges:
        if ref.edge_type != "IMPORTS":
            non_import_refs.append(ref)
            continue

        src_file = ref.src_file or file_path_by_node_id.get(ref.src_id, "")
        targets: list[str] = []
        rel_resolved = _resolve_relative_import(src_file, ref.target_name)
        src_family = _language_family(src_file)
        if src_family == "c":
            targets = [
                file_node_by_path[p] for p in _resolve_c_include(src_file, ref.target_name, files_by_basename)
            ]
        elif src_family == "rust":
            if rust_crates is None:
                rust_crates = _rust_crates(
                    getattr(db, "repo_root", None),
                    [
                        r[0]
                        for r in db.struct_conn.execute(
                            "SELECT path FROM files WHERE branch = ? AND path LIKE '%Cargo.toml'", (branch,)
                        )
                    ],
                )
            hit = _resolve_rust_use(src_file, ref.target_name, file_by_rel_no_ext, rust_crates)
            targets = [hit] if hit else []
        elif ref.exact_module:
            targets = file_by_stem.get(ref.target_name, [])
        elif rel_resolved is not None:
            if src_family == "js":
                rel_resolved = _strip_js_ext(rel_resolved)
            for cand in (rel_resolved, f"{rel_resolved}/__init__", f"{rel_resolved}/index"):
                if cand in file_by_rel_no_ext:
                    targets.append(file_by_rel_no_ext[cand])
                    break
        elif src_family == "js":
            if js_map is None:
                js_map = _JsModuleMap(
                    getattr(db, "repo_root", None),
                    [
                        r[0]
                        for r in db.struct_conn.execute(
                            "SELECT path FROM files WHERE branch = ? AND (path LIKE '%package.json' OR "
                            "path LIKE '%tsconfig%.json' OR path LIKE '%jsconfig.json')",
                            (branch,),
                        )
                    ],
                )
            for base in js_map.candidates(ref.target_name) or []:
                hit = next((c for c in (base, f"{base}/index") if c in file_by_rel_no_ext), None)
                if hit:
                    targets = [file_by_rel_no_ext[hit]]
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

    # Rust: `use crate::runtime::Handle` lands on runtime/mod.rs, which re-exports Handle with its
    # own `pub use handle::Handle`; the files a module file imports count as imported too.
    rust_mod_imports = {
        f: set(imps)
        for f, imps in imported_files_by_src.items()
        if f.endswith(".rs") and (f.endswith(("/mod.rs", "/lib.rs")) or f.removesuffix(".rs") + "/" in rust_dirs)
    }
    for src_file, imps in imported_files_by_src.items():
        if src_file.endswith(".rs"):
            for mod_file in [m for m in imps if m in rust_mod_imports]:
                imps.update(rust_mod_imports[mod_file] - {src_file})

    types = TypeResolver(db, by_name, kind_by_node_id, file_path_by_node_id, imported_files_by_src)
    external = _external_names(raw_edges, file_by_stem)
    unlinked: dict[str, Counter[str]] = {ref.src_file: Counter() for ref in raw_edges if ref.src_file}

    # Pass B: Resolve CALLS / INHERITS / DOCUMENTS prioritizing same-file & imported modules
    for ref in non_import_refs:
        src_file = ref.src_file or file_path_by_node_id.get(ref.src_id, "")
        targets: list[str] = []
        forced_conf: str | None = None
        found: str | None = None

        if ref.receiver_type:  # `db.get_memory()` with `db: CognoiaDB`: that class or its bases
            found, settled = types.target(ref.receiver_type, ref.target_name, src_file)
            if found and found != ref.src_id and (not ref.is_read or types.is_property(found)):
                resolved.append(CodeEdgeInput(ref.src_id, found, ref.edge_type, "EXTRACTED", ref.source))
                resolved.extend(
                    CodeEdgeInput(ref.src_id, sub, ref.edge_type, "INFERRED", ref.source)
                    for sub in types.overrides(ref.receiver_type, ref.target_name, src_file)
                    if sub != ref.src_id
                )
            if ref.is_read or _own_name(ref.src_id) == ref.target_name or (settled and (found or ref.on_object)):
                continue

        reachable = partial(_bare_call_reachable, ref, src_file, kind_by_node_id=kind_by_node_id,
                            file_path_by_node_id=file_path_by_node_id)
        if ref.type_qualifier:
            reachable = partial(_of_type, reachable, _qualifier_type(ref))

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
                elif ref.target_name in _BUILTIN_METHOD_NAMES and not found:
                    # Not a module, so an object of unknown type: `sess.get()` is a dict.
                    targets = []
                else:
                    forced_conf = "INFERRED"

        if not targets and ref.on_object:
            # `obj.foo()` on an object of unknown type: only the same file or an imported
            # module counts; `path.write_text()` is not the one `write_text` in the repo.
            if src_file in unlinked and not _is_external(ref, external.get(src_file, set()), by_name) and any(
                kind_by_node_id[c] in ("function", "method")
                and not is_test_path(file_path_by_node_id[c])
                and _language_family(file_path_by_node_id[c]) == _language_family(src_file)
                for c in by_name.get(ref.target_name, ())
            ):
                unlinked[src_file][ref.target_name] += 1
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
            if dst_id == ref.src_id or dst_id == found:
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
    db.replace_unlinked_calls(branch, unlinked)
    # The same pair can be linked twice (`self.run()` and `child.run()`), and the last one stored
    # wins: what the parser saw must not be overwritten by a guess.
    resolved.sort(key=lambda e: e.confidence == "EXTRACTED")
    return resolved


def _own_name(node_id: str) -> str:
    """`master:a.py::Repo.load@12` -> `load`."""
    return node_id.rsplit("::", 1)[-1].split("@", 1)[0].rsplit(".", 1)[-1]


def _external_names(raw_edges: list[RawEdgeRef], file_by_stem: dict[str, list[str]]) -> dict[str, set[str]]:
    """Per file, names imported from outside the repository (`json`, `Path`): calls on them are
    known not to reach the graph, so they do not count as unlinked."""
    out: dict[str, set[str]] = {}
    ours = {stem.split(".", 1)[0] for stem in file_by_stem}
    for ref in raw_edges:
        if ref.edge_type == "IMPORTS" and not ref.target_name.startswith("."):
            root = re.split(r"[./:]", ref.target_name, maxsplit=1)[0]
            if root not in ours:
                out.setdefault(ref.src_file, set()).update(p for p in re.split(r"[./:]+", ref.target_name) if p)
    return out


def _is_external(ref: RawEdgeRef, external: set[str], by_name: dict[str, list[str]]) -> bool:
    root = re.split(r"[.(\[]", ref.receiver, maxsplit=1)[0]
    if root in external or ref.receiver[:1] in "\"'[{":
        return True
    declared = ref.receiver_type.split(".", 1)[0].removesuffix("()")
    return bool(declared) and declared not in by_name  # `path: Path`: a class the graph has not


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
