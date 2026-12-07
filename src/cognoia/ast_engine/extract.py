"""Deterministic Tree-sitter AST extractor and Jupyter `.ipynb` extractor."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tree_sitter import Node
from tree_sitter_language_pack import get_parser

from cognoia.ast_engine.detect import DiscoveredFile
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class RawEdgeRef:
    src_id: str
    target_name: str
    edge_type: str  # 'IMPORTS' | 'CALLS' | 'INHERITS' | 'DOCUMENTS' | 'CELL_USES'
    confidence: str = "EXTRACTED"
    source: str = "ast"
    src_file: str = ""
    # CALLS only: `obj.foo()` on some object (not self/this/cls/super). Its type is
    # unknown, so a same-named symbol elsewhere in the repo is not evidence of a call.
    on_object: bool = False
    receiver: str = ""  # CALLS on an object: the text before the last dot (`registry` in `registry.build()`)
    # CALLS only: plain `foo()` with no receiver at all. It never reaches a method
    # (except via implicit `this` in Java/C++/C#, inside the same file).
    bare: bool = False
    # IMPORTS only: `pkg.mod` from `from pkg import mod`. Links only to a module with
    # exactly that path (the imported name is often a function or variable, not a file).
    exact_module: bool = False


@dataclass
class FileExtraction:
    nodes: list[CodeNodeInput] = field(default_factory=list)
    raw_edges: list[RawEdgeRef] = field(default_factory=list)
    direct_edges: list[CodeEdgeInput] = field(default_factory=list)


@dataclass(frozen=True)
class LanguageSpec:
    class_types: tuple[str, ...]
    function_types: tuple[str, ...]
    interface_types: tuple[str, ...] = ()
    enum_types: tuple[str, ...] = ()
    import_types: tuple[str, ...] = ()
    call_types: tuple[str, ...] = ()
    body_types: tuple[str, ...] = ("block", "statement_block", "compound_statement")


LANGUAGE_SPECS: dict[str, LanguageSpec] = {
    "python": LanguageSpec(
        class_types=("class_definition",),
        function_types=("function_definition",),
        import_types=("import_statement", "import_from_statement"),
        call_types=("call",),
        body_types=("block",),
    ),
    "javascript": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("function_declaration", "method_definition", "arrow_function"),
        import_types=("import_statement",),
        call_types=("call_expression",),
        body_types=("statement_block",),
    ),
    "typescript": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("function_declaration", "method_definition", "arrow_function"),
        interface_types=("interface_declaration",),
        enum_types=("enum_declaration",),
        import_types=("import_statement",),
        call_types=("call_expression",),
        body_types=("statement_block",),
    ),
    "tsx": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("function_declaration", "method_definition", "arrow_function"),
        interface_types=("interface_declaration",),
        enum_types=("enum_declaration",),
        import_types=("import_statement",),
        call_types=("call_expression",),
        body_types=("statement_block",),
    ),
    "go": LanguageSpec(
        class_types=("type_spec",),
        function_types=("function_declaration", "method_declaration"),
        import_types=("import_spec",),
        call_types=("call_expression",),
        body_types=("block",),
    ),
    "rust": LanguageSpec(
        class_types=("struct_item", "impl_item"),
        function_types=("function_item",),
        interface_types=("trait_item",),
        enum_types=("enum_item",),
        import_types=("use_declaration",),
        call_types=("call_expression",),
        body_types=("block",),
    ),
    "java": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("method_declaration", "constructor_declaration"),
        interface_types=("interface_declaration",),
        enum_types=("enum_declaration",),
        import_types=("import_declaration",),
        call_types=("method_invocation",),
        body_types=("block",),
    ),
    "c": LanguageSpec(
        class_types=("struct_specifier",),
        function_types=("function_definition",),
        enum_types=("enum_specifier",),
        import_types=("preproc_include",),
        call_types=("call_expression",),
        body_types=("compound_statement",),
    ),
    "cpp": LanguageSpec(
        class_types=("class_specifier", "struct_specifier"),
        function_types=("function_definition",),
        enum_types=("enum_specifier",),
        import_types=("preproc_include",),
        call_types=("call_expression",),
        body_types=("compound_statement",),
    ),
}

DEFAULT_SPEC = LanguageSpec(
    class_types=("class_declaration", "class_definition", "struct_item", "struct_specifier"),
    function_types=(
        "function_definition",
        "function_declaration",
        "method_declaration",
        "method_definition",
        "function_item",
    ),
    interface_types=("interface_declaration", "trait_item"),
    enum_types=("enum_declaration", "enum_item"),
    import_types=("import_statement", "import_declaration", "use_declaration"),
    call_types=("call", "call_expression", "method_invocation"),
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_name(node: Node, source_bytes: bytes) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return _node_text(name_node, source_bytes).strip()
    if node.type == "impl_item":
        type_node = node.child_by_field_name("type")
        if type_node is not None:
            return _node_text(type_node, source_bytes).strip()
    for child in node.children:
        if child.type in ("identifier", "type_identifier", "property_identifier"):
            return _node_text(child, source_bytes).strip()
    return None


def _extract_signature_text(node: Node, source_bytes: bytes, spec: LanguageSpec) -> str:
    """Extract the declaration header excluding the function/class body."""
    target = node
    # Include Python decorators if wrapped in decorated_definition
    parent = node.parent
    prefix = ""
    if parent is not None and parent.type == "decorated_definition":
        decorators = [
            _node_text(c, source_bytes) for c in parent.children if c.type == "decorator"
        ]
        if decorators:
            prefix = " ".join(decorators) + " "

    body_node = node.child_by_field_name("body")
    if body_node is None:
        for child in node.children:
            if child.type in spec.body_types:
                body_node = child
                break

    if body_node is not None and body_node.start_byte > target.start_byte:
        header = source_bytes[target.start_byte : body_node.start_byte].decode(
            "utf-8", errors="replace"
        )
        return _normalize_ws(prefix + header.rstrip(": {"))

    first_line = _node_text(target, source_bytes).splitlines()[0]
    return _normalize_ws(prefix + first_line)


_SELF_RECEIVERS = {"self", "this", "cls", "super()", "super", "Self"}


def _collect_calls(node: Node, source_bytes: bytes, spec: LanguageSpec) -> list[tuple[str, str, str]]:
    """Called names as (leaf, kind, head): kind is "bare" (`foo()`), "self" (`self.foo()`,
    `mod::foo()`) or "object" (`p.mkdir()`: a module or an object of unknown type, `head` = `p`)."""
    calls: list[tuple[str, str, str]] = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type in spec.call_types:
            func_node = cur.child_by_field_name("function") or cur.child_by_field_name("name")
            if func_node is not None:
                raw = _node_text(func_node, source_bytes).strip()
                # Java keeps the receiver in a separate `object` field
                obj_node = cur.child_by_field_name("object")
                if obj_node is not None:
                    raw = f"{_node_text(obj_node, source_bytes).strip()}.{raw}"
                raw = raw.replace("?.", ".").replace("->", ".")
                head, _, leaf = raw.rpartition(".")
                path_qualified = "::" in leaf
                leaf = leaf.split("::")[-1]
                if leaf:
                    if head and head not in _SELF_RECEIVERS:
                        receiver = "object"
                    elif head or path_qualified:
                        receiver = "self"
                    else:
                        receiver = "bare"
                    calls.append((leaf, receiver, head))
        stack.extend(reversed(cur.children))
    return calls


def _collect_python_superclasses(node: Node, source_bytes: bytes) -> list[str]:
    supers: list[str] = []
    arg_list = node.child_by_field_name("superclasses")
    if arg_list is None:
        return supers
    for child in arg_list.children:
        if child.type in ("identifier", "attribute"):
            text = _node_text(child, source_bytes).strip()
            supers.append(text.split(".")[-1])
    return supers


def _collect_imports(root: Node, source_bytes: bytes, spec: LanguageSpec) -> list[str]:
    """Imported module names; `=pkg.mod` marks a `from pkg import mod` member (exact match only)."""
    imports: list[str] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        if cur.type in spec.import_types:
            text = _node_text(cur, source_bytes).strip()
            if cur.type == "import_from_statement":
                m_from = re.match(
                    r"^from\s+(\.+[A-Za-z0-9_.]*|[A-Za-z_][A-Za-z0-9_.]*)\s+import\s+(.+)$",
                    text,
                    re.DOTALL,
                )
                if m_from:
                    mod = m_from.group(1)
                    syms_raw = m_from.group(2)
                    if mod.rstrip(".") == "":
                        for sym in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", syms_raw):
                            if sym != "as":
                                imports.append(f"{mod}{sym}")
                    else:
                        imports.append(mod)
                        for sym in re.findall(r"[A-Za-z_][A-Za-z0-9_]*(?:\s+as\s+[A-Za-z_][A-Za-z0-9_]*)?", syms_raw):
                            imports.append(f"={mod}.{sym.split()[0]}")
                    continue
            quoted = re.findall(r"['\"]([^'\"]+)['\"]", text)
            if quoted:
                imports.extend(quoted)
                continue
            for m in re.findall(r"\.?[A-Za-z_][A-Za-z0-9_./]*", text):
                if m not in {"import", "from", "as", "use", "include", "require"}:
                    imports.append(m)
            continue
        stack.extend(reversed(cur.children))
    return imports


def extract_code_source(
    *,
    branch: str,
    rel_path: str,
    language: str,
    source_text: str,
    id_prefix: str = "",
    include_file_node: bool = True,
) -> FileExtraction:
    """Parse source text with Tree-sitter and emit deterministic AST nodes and edge refs."""
    extraction = FileExtraction()
    source_bytes = source_text.encode("utf-8", errors="replace")
    lines = source_text.splitlines()
    file_node_id = f"{branch}:{rel_path}::<file>"

    if include_file_node:
        extraction.nodes.append(
            CodeNodeInput(
                id=file_node_id,
                branch=branch,
                kind="file",
                name=Path(rel_path).name,
                signature=rel_path,
                start_line=1,
                end_line=max(1, len(lines)),
                signature_hash=_sha256(rel_path),
                body_hash=_sha256(source_text),
                content_for_fts=f"{rel_path}\n{source_text[:4000]}",
            )
        )

    try:
        parser = get_parser(language)  # type: ignore[arg-type]
    except (LookupError, ValueError, RuntimeError):
        return extraction

    tree = parser.parse(source_bytes)
    root = tree.root_node
    spec = LANGUAGE_SPECS.get(language, DEFAULT_SPEC)

    for imp in _collect_imports(root, source_bytes, spec):
        extraction.raw_edges.append(
            RawEdgeRef(
                src_id=file_node_id,
                target_name=imp.removeprefix("="),
                edge_type="IMPORTS",
                source="import_resolver",
                src_file=rel_path,
                exact_module=imp.startswith("="),
            )
        )

    seen_ids: set[str] = {file_node_id}

    def _walk(node: Node, class_stack: list[str]) -> None:
        symbol_kind: str | None = None
        if node.type in spec.class_types:
            symbol_kind = "class"
        elif node.type in spec.interface_types:
            symbol_kind = "interface"
        elif node.type in spec.enum_types:
            symbol_kind = "enum"
        elif node.type in spec.function_types:
            symbol_kind = "method" if class_stack else "function"

        if symbol_kind is not None:
            name = _extract_name(node, source_bytes)
            if name:
                qual_name = ".".join([*class_stack, name]) if class_stack else name
                if id_prefix:
                    qual_name = f"{id_prefix}.{qual_name}"
                node_id = f"{branch}:{rel_path}::{qual_name}"
                if node_id in seen_ids:
                    # Same name defined again: suffix the line. Several same-named
                    # symbols can share a line (e.g. `xs.map(f => ...).filter(f => ...)`
                    # in JS/TS), so fall back to line:column, then a counter.
                    base_id = node_id
                    row, col = node.start_point
                    node_id = f"{base_id}@{row + 1}"
                    if node_id in seen_ids:
                        node_id = f"{base_id}@{row + 1}:{col + 1}"
                    n = 2
                    while node_id in seen_ids:
                        node_id = f"{base_id}@{row + 1}:{col + 1}#{n}"
                        n += 1
                seen_ids.add(node_id)

                sig_text = _extract_signature_text(node, source_bytes, spec)
                full_text = _node_text(node, source_bytes)
                # Normalize internal blank lines slightly while preserving code semantics
                body_norm = "\n".join(line.rstrip() for line in full_text.splitlines()).strip()

                extraction.nodes.append(
                    CodeNodeInput(
                        id=node_id,
                        branch=branch,
                        kind=symbol_kind,
                        name=name,
                        signature=sig_text,
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        signature_hash=_sha256(sig_text),
                        body_hash=_sha256(body_norm),
                        content_for_fts=f"{qual_name} {sig_text}\n{body_norm[:2000]}",
                    )
                )

                if symbol_kind == "class" and language == "python":
                    for base in _collect_python_superclasses(node, source_bytes):
                        extraction.raw_edges.append(
                            RawEdgeRef(
                                src_id=node_id,
                                target_name=base,
                                edge_type="INHERITS",
                                src_file=rel_path,
                            )
                        )

                if symbol_kind in ("function", "method"):
                    for callee, receiver, head in _collect_calls(node, source_bytes, spec):
                        if callee != name:
                            extraction.raw_edges.append(
                                RawEdgeRef(
                                    src_id=node_id,
                                    target_name=callee,
                                    edge_type="CALLS",
                                    src_file=rel_path,
                                    on_object=receiver == "object",
                                    receiver=head if receiver == "object" else "",
                                    bare=receiver == "bare",
                                )
                            )

                if symbol_kind in ("class", "interface"):
                    for child in node.children:
                        _walk(child, [*class_stack, name])
                    return

        for child in node.children:
            _walk(child, class_stack)

    _walk(root, [])
    return extraction


def extract_notebook(
    *,
    branch: str,
    rel_path: str,
    source_text: str,
) -> FileExtraction:
    """First-class Jupyter `.ipynb` extractor: cells, AST symbols, `DOCUMENTS`, and `CELL_USES`."""
    extraction = FileExtraction()
    try:
        nb: dict[str, Any] = json.loads(source_text)
    except json.JSONDecodeError:
        return extraction

    cells = nb.get("cells", [])
    file_node_id = f"{branch}:{rel_path}::<file>"
    extraction.nodes.append(
        CodeNodeInput(
            id=file_node_id,
            branch=branch,
            kind="file",
            name=Path(rel_path).name,
            signature=rel_path,
            start_line=1,
            end_line=max(1, len(cells)),
            signature_hash=_sha256(rel_path),
            body_hash=_sha256(source_text),
            content_for_fts=rel_path,
        )
    )

    defined_in_cell: dict[str, str] = {}
    pending_doc_ids: list[str] = []

    for idx, cell in enumerate(cells):
        cell_type = cell.get("cell_type", "")
        raw_src = cell.get("source", "")
        cell_src = "".join(raw_src) if isinstance(raw_src, list) else str(raw_src)
        cell_name = f"cell_{idx:03d}"
        cell_id = f"{branch}:{rel_path}::{cell_name}"

        if cell_type == "markdown":
            first_line = next((ln.strip("# ").strip() for ln in cell_src.splitlines() if ln.strip()), cell_name)
            extraction.nodes.append(
                CodeNodeInput(
                    id=cell_id,
                    branch=branch,
                    kind="doc_section",
                    name=first_line[:80],
                    signature=first_line[:120],
                    start_line=idx + 1,
                    end_line=idx + 1,
                    signature_hash=_sha256(first_line),
                    body_hash=_sha256(cell_src.strip()),
                    content_for_fts=cell_src[:2000],
                )
            )
            pending_doc_ids.append(cell_id)
        elif cell_type == "code":
            # Strip IPython magic lines before Tree-sitter parsing
            py_lines = [
                ln if not ln.lstrip().startswith(("!", "%")) else f"# {ln}"
                for ln in cell_src.splitlines()
            ]
            clean_py = "\n".join(py_lines)

            extraction.nodes.append(
                CodeNodeInput(
                    id=cell_id,
                    branch=branch,
                    kind="notebook_cell",
                    name=cell_name,
                    signature=f"{cell_name} ({len(py_lines)} lines)",
                    start_line=idx + 1,
                    end_line=idx + 1,
                    signature_hash=_sha256(cell_name),
                    body_hash=_sha256(clean_py.strip()),
                    content_for_fts=f"{cell_name}\n{clean_py[:2000]}",
                )
            )

            for doc_id in pending_doc_ids:
                extraction.direct_edges.append(
                    CodeEdgeInput(src_id=doc_id, dst_id=cell_id, edge_type="DOCUMENTS", source="ast")
                )
            pending_doc_ids.clear()

            # Cross-cell usage tracking (simple identifier & def analysis)
            used_tokens = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", clean_py))
            for tok in used_tokens:
                provider_cell = defined_in_cell.get(tok)
                if provider_cell and provider_cell != cell_id:
                    extraction.direct_edges.append(
                        CodeEdgeInput(
                            src_id=cell_id,
                            dst_id=provider_cell,
                            edge_type="CELL_USES",
                            source="ast",
                        )
                    )

            for m in re.finditer(r"^(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)|^([A-Za-z_][A-Za-z0-9_]*)\s*=", clean_py, re.MULTILINE):
                sym = m.group(1) or m.group(2)
                if sym:
                    defined_in_cell[sym] = cell_id

            sub_ext = extract_code_source(
                branch=branch,
                rel_path=rel_path,
                language="python",
                source_text=clean_py,
                id_prefix=cell_name,
                include_file_node=False,
            )
            extraction.nodes.extend(sub_ext.nodes)
            extraction.raw_edges.extend(sub_ext.raw_edges)

    return extraction


def extract_file(branch: str, item: DiscoveredFile) -> FileExtraction:
    """Extract structural nodes and edge references from a discovered file."""
    if item.abs_path.suffix.lower() == ".pdf":
        from cognoia.ast_engine.sql_docs import extract_pdf_doc

        return extract_pdf_doc(branch=branch, rel_path=item.rel_path, abs_path=item.abs_path)

    text = item.abs_path.read_text(encoding="utf-8", errors="replace")

    if item.kind == "notebook":
        return extract_notebook(branch=branch, rel_path=item.rel_path, source_text=text)

    if item.kind == "schema":
        from cognoia.ast_engine.sql_docs import extract_sql_schema

        return extract_sql_schema(branch=branch, rel_path=item.rel_path, source_text=text)

    if item.kind == "doc" and item.abs_path.suffix.lower() in {".md", ".markdown"}:
        from cognoia.ast_engine.sql_docs import extract_markdown_doc

        return extract_markdown_doc(branch=branch, rel_path=item.rel_path, source_text=text)

    if item.kind == "code" and item.language:
        return extract_code_source(
            branch=branch,
            rel_path=item.rel_path,
            language=item.language,
            source_text=text,
        )

    # Other docs and configs: index file-level node into FTS5 + structure.db
    lines = text.splitlines()
    file_node_id = f"{branch}:{item.rel_path}::<file>"
    return FileExtraction(
        nodes=[
            CodeNodeInput(
                id=file_node_id,
                branch=branch,
                kind="doc_section" if item.kind == "doc" else "file",
                name=Path(item.rel_path).name,
                signature=item.rel_path,
                start_line=1,
                end_line=max(1, len(lines)),
                signature_hash=_sha256(item.rel_path),
                body_hash=_sha256(text),
                content_for_fts=f"{item.rel_path}\n{text[:4000]}",
            )
        ]
    )
