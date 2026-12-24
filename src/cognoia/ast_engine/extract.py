"""Deterministic Tree-sitter AST extractor and Jupyter `.ipynb` extractor."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tree_sitter import Language, Node, Parser
from tree_sitter_language_pack import get_parser

from cognoia.ast_engine.data_refs import attach_holders, scan_data_refs, table_nodes_from_refs
from cognoia.ast_engine.detect import DiscoveredFile
from cognoia.ast_engine.py_types import receiver_types
from cognoia.ast_engine.records import FileExtraction, RawEdgeRef
from cognoia.ast_engine.sql_docs import extract_markdown_doc, extract_pdf_doc, extract_sql_schema
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_parser(language: str) -> Parser:
    """Tree-sitter parser for `language`. The offline language pack (ADR-002) ships no
    usable C# grammar, so C# comes from the official `tree-sitter-c-sharp` wheel."""
    if language == "c_sharp":
        import tree_sitter_c_sharp

        return Parser(Language(tree_sitter_c_sharp.language()))
    return get_parser(language)  # type: ignore[arg-type]


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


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
        function_types=(
            "function_declaration", "generator_function_declaration", "method_definition",
            "arrow_function", "function_expression",
        ),
        import_types=("import_statement",),
        call_types=("call_expression",),
        body_types=("statement_block",),
    ),
    "typescript": LanguageSpec(
        class_types=("class_declaration",),
        function_types=(
            "function_declaration", "generator_function_declaration", "method_definition",
            "arrow_function", "function_expression",
        ),
        interface_types=("interface_declaration",),
        enum_types=("enum_declaration",),
        import_types=("import_statement",),
        call_types=("call_expression",),
        body_types=("statement_block",),
    ),
    "tsx": LanguageSpec(
        class_types=("class_declaration",),
        function_types=(
            "function_declaration", "generator_function_declaration", "method_definition",
            "arrow_function", "function_expression",
        ),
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
        # `impl Store` / `impl Load for Store` are not definitions: they only put their
        # methods under `Store` (see _walk); counting them duplicated the struct node.
        class_types=("struct_item",),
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
    "c_sharp": LanguageSpec(
        class_types=("class_declaration", "struct_declaration", "record_declaration"),
        function_types=("method_declaration", "constructor_declaration", "local_function_statement"),
        interface_types=("interface_declaration",),
        enum_types=("enum_declaration",),
        import_types=("using_directive",),
        call_types=("invocation_expression",),
        body_types=("block",),
    ),
    "kotlin": LanguageSpec(
        class_types=("class_declaration", "object_declaration"),
        function_types=("function_declaration",),
        import_types=("import_header",),
        call_types=("call_expression",),
        body_types=("function_body", "class_body"),
    ),
    "swift": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("function_declaration",),
        interface_types=("protocol_declaration",),
        import_types=("import_declaration",),
        call_types=("call_expression",),
        body_types=("function_body", "class_body"),
    ),
    "scala": LanguageSpec(
        class_types=("class_definition", "object_definition"),
        function_types=("function_definition",),
        interface_types=("trait_definition",),
        enum_types=("enum_definition",),
        import_types=("import_declaration",),
        call_types=("call_expression",),
        body_types=("template_body", "block"),
    ),
    "ruby": LanguageSpec(
        class_types=("class", "module"),
        function_types=("method", "singleton_method"),
        call_types=("call",),
        body_types=("body_statement",),
    ),
    "php": LanguageSpec(
        class_types=("class_declaration",),
        function_types=("function_definition", "method_declaration"),
        interface_types=("interface_declaration", "trait_declaration"),
        enum_types=("enum_declaration",),
        import_types=("namespace_use_declaration",),
        call_types=(
            "function_call_expression",
            "member_call_expression",
            "nullsafe_member_call_expression",
            "scoped_call_expression",
        ),
        body_types=("compound_statement", "declaration_list"),
    ),
    "lua": LanguageSpec(
        class_types=(),
        function_types=("function_declaration",),
        call_types=("function_call",),
        body_types=("block",),
    ),
    "bash": LanguageSpec(
        class_types=(),
        function_types=("function_definition",),
        call_types=("command",),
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


_DECLARATOR_NAMES = ("identifier", "field_identifier", "qualified_identifier", "destructor_name", "operator_name")
_NAME_CHILDREN = ("identifier", "type_identifier", "property_identifier", "simple_identifier", "constant")


def _leaf_name(text: str) -> str:
    """`Foo::bar` (C++), `M.foo` / `M:foo` (Lua) -> the defined name itself."""
    return re.split(r"::|[.:]", text.strip())[-1].strip()


def _extract_name(node: Node, source_bytes: bytes) -> str | None:
    name_node = node.child_by_field_name("name")
    if name_node is not None:
        return _leaf_name(_node_text(name_node, source_bytes)) or None
    if node.type == "impl_item":
        type_node = node.child_by_field_name("type")
        if type_node is not None:
            return _node_text(type_node, source_bytes).strip()
    # C/C++: `int *Foo::bar(int)` keeps the name inside nested declarators
    decl = node.child_by_field_name("declarator")
    while decl is not None and decl.type not in _DECLARATOR_NAMES:
        decl = decl.child_by_field_name("declarator")
    if decl is not None:
        return _leaf_name(_node_text(decl, source_bytes)) or None
    for child in node.children:
        if child.type in _NAME_CHILDREN:
            return _node_text(child, source_bytes).strip()
    return None


# JS/TS: an arrow or function expression has no name of its own; it takes the name it is bound
# to (`const A = () => {}`, `obj.f = function () {}`, `{ k: () => {} }`, a class field), also
# through `memo(...)`/`forwardRef(...)` and `as`/`satisfies`. Unbound callbacks are no symbol:
# their calls already count for the enclosing function (ADR-057).
_JS_LANGS = ("javascript", "typescript", "tsx")
_JS_FUNC_EXPR = frozenset({"arrow_function", "function_expression"})
_JS_WRAPPERS = frozenset({
    "parenthesized_expression", "as_expression", "satisfies_expression", "non_null_expression",
    "type_assertion",
})
_JS_HOC = frozenset({
    "memo", "forwardRef", "useCallback", "observer", "debounce", "throttle", "once",
    "defineComponent", "defineAsyncComponent",
})
_JS_NAME = re.compile(r"[A-Za-z_$][\w$]*")


def _js_bound_name(node: Node, source_bytes: bytes) -> tuple[str, Node] | None:
    """(name, binding node) for a JS/TS function expression, None when it is an anonymous callback."""
    cur = node
    parent = cur.parent
    while parent is not None:
        if parent.type in _JS_WRAPPERS:
            cur, parent = parent, parent.parent
            continue
        if parent.type == "arguments" and parent.parent is not None and parent.parent.type == "call_expression":
            fn = parent.parent.child_by_field_name("function")
            first = parent.named_children[0] if parent.named_child_count else None
            if fn is not None and first == cur and _leaf_name(_node_text(fn, source_bytes)) in _JS_HOC:
                cur, parent = parent.parent, parent.parent.parent
                continue
            return None
        break
    if parent is None:
        return None
    key: Node | None = None
    if parent.type == "variable_declarator" and parent.child_by_field_name("value") == cur:
        key = parent.child_by_field_name("name")
    elif parent.type == "assignment_expression" and parent.child_by_field_name("right") == cur:
        key = parent.child_by_field_name("left")
        if key is not None and key.type == "member_expression":
            key = key.child_by_field_name("property")
    elif parent.type == "pair" and parent.child_by_field_name("value") == cur:
        key = parent.child_by_field_name("key")
    elif parent.type in ("public_field_definition", "field_definition"):
        key = parent.child_by_field_name("name") or parent.child_by_field_name("property")
    if key is None:
        return None
    text = _node_text(key, source_bytes).strip().strip("'\"`")
    return (text, parent) if _JS_NAME.fullmatch(text) else None


# C/C++ through the preprocessor: tree-sitter sees the code before macro expansion (ADR-056).
_C_LANGS = ("c", "cpp")
_MACRO_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
_C_TOP = frozenset({
    "translation_unit", "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif",
    "preproc_elifdef", "declaration_list", "linkage_specification",
})


def _c_test_macro_name(node: Node, source_bytes: bytes) -> str | None:
    """`TEST_F(Suite, Name) { ... }` (gtest and friends): no return type, an ALL_CAPS callee and
    bare-name arguments. The test is `Suite.Name`, not one more function called TEST_F."""
    if node.child_by_field_name("type") is not None:
        return None
    decl = node.child_by_field_name("declarator")
    if decl is None or decl.type != "function_declarator":
        return None
    callee = decl.child_by_field_name("declarator")
    params = decl.child_by_field_name("parameters")
    if callee is None or params is None or not _MACRO_NAME.fullmatch(_node_text(callee, source_bytes)):
        return None
    args = [_node_text(a, source_bytes).strip() for a in params.named_children]
    if not args or not all(re.fullmatch(r"\w+", a) for a in args):
        return None
    return ".".join(args[:2])


def _declares_function(node: Node) -> bool:
    """C/C++: the declarator chain of a definition holds a parameter list. Without one it is a
    macro misread as a definition: `for_each_cpu(cpu) {` in a body, `namespace x {` in C."""
    decl = node.child_by_field_name("declarator")
    while decl is not None:
        if decl.type == "function_declarator":
            return True
        decl = decl.child_by_field_name("declarator")
    return False


def _inside_c_function(node: Node) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type == "function_definition" and _declares_function(parent):
            return True
        parent = parent.parent
    return False


def _c_macro_definition_name(node: Node, source_bytes: bytes) -> str | None:
    """`TEST_BEGIN(test_x) {...}`, `SYSCALL_DEFINE0(getpid) {...}`: a function written through a
    macro (upper-case name); the identifier in parentheses names it."""
    typ = node.child_by_field_name("type")
    decl = node.child_by_field_name("declarator")
    if typ is None or decl is None or decl.type != "parenthesized_declarator":
        return None
    if not _MACRO_NAME.fullmatch(_node_text(typ, source_bytes)):
        return None
    inner = decl.named_children
    if len(inner) == 1 and inner[0].type == "identifier":
        return _node_text(inner[0], source_bytes)
    return None


def _c_macro_call_name(stmt: Node | None, source_bytes: bytes) -> str | None:
    """`SYSCALL_DEFINE3(open, const char __user *, filename, ...)` before a block parses as a call
    statement and a loose block; the first argument names the function."""
    if stmt is None or stmt.type != "expression_statement" or not stmt.named_children:
        return None
    call = stmt.named_children[0]
    if call.type != "call_expression":
        return None
    fn, args = call.child_by_field_name("function"), call.child_by_field_name("arguments")
    if fn is None or args is None or fn.type != "identifier":
        return None
    if not _MACRO_NAME.fullmatch(_node_text(fn, source_bytes)) or not args.named_children:
        return None
    first = args.named_children[0]
    return _node_text(first, source_bytes) if first.type == "identifier" else None


def _go_receiver_type(node: Node, source_bytes: bytes) -> str | None:
    """Type name of a Go method receiver: `(r *Repo[T])` -> `Repo`. None elsewhere."""
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return None
    m = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\)\s*$", _node_text(receiver, source_bytes))
    return m.group(1) if m else None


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


_SELF_RECEIVERS = {"self", "this", "cls", "super()", "super", "Self", "$this", "static", "parent"}


def _collect_calls(
    node: Node, source_bytes: bytes, spec: LanguageSpec, types: dict[int, str]
) -> list[tuple[str, str, str, str]]:
    """Called names as (leaf, kind, head, type): kind is "bare" (`foo()`), "self" (`self.foo()`,
    `mod::foo()`), "object" (`p.mkdir()`: a module or an object, `head` = `p`) or "read" (`p.name`,
    only when the type of `p` is known: it may be a property). `type` is the receiver's type
    expression when the file says it (`types`, Python only)."""
    calls: list[tuple[str, str, str, str]] = []
    called: set[int] = set()  # `obj.foo` nodes that are the callee of a call
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type in spec.call_types:
            func_node = (
                cur.child_by_field_name("function")
                or cur.child_by_field_name("name")
                or cur.child_by_field_name("method")  # Ruby
            )
            if func_node is None and cur.named_child_count:
                # Kotlin/Swift: `callee(args)` has no field; the callee is the first child
                first = cur.named_children[0]
                if first.type in ("simple_identifier", "navigation_expression", "identifier"):
                    func_node = first
            if func_node is not None:
                raw = _node_text(func_node, source_bytes).strip()
                # Java/PHP `object`, Ruby `receiver`, PHP `Foo::bar()` `scope`: separate field
                obj_node = (
                    cur.child_by_field_name("object")
                    or cur.child_by_field_name("receiver")
                    or cur.child_by_field_name("scope")
                )
                if obj_node is not None:
                    raw = f"{_node_text(obj_node, source_bytes).strip()}.{raw}"
                raw = raw.replace("?.", ".").replace("->", ".")
                raw = re.sub(r"(?<!:):(?!:)", ".", raw)  # Lua `obj:method()`
                head, _, leaf = raw.rpartition(".")
                path_qualified = "::" in leaf
                segs = leaf.split("::")
                leaf = segs[-1]
                qual = segs[-2].split("<")[0] if path_qualified and not head else ""
                if leaf:
                    if head and head not in _SELF_RECEIVERS:
                        receiver = "object"
                    elif head or path_qualified:
                        receiver = "self"
                    else:
                        receiver = "bare"
                    if receiver == "self" and re.fullmatch(r"[A-Z]\w*", qual):
                        head = "::" + qual  # `Foo::new`: the type, kept for resolution
                    calls.append((leaf, receiver, head, types.get(func_node.id, "")))
                    called.add(func_node.id)
        elif types and cur.type == "attribute" and cur.id not in called and cur.id in types:
            calls.append((_node_text(cur.child_by_field_name("attribute"), source_bytes), "read", "", types[cur.id]))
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


def _rust_use_paths(node: Node | None, source_bytes: bytes, prefix: str = "") -> list[str]:
    """`use a::{b, c::{D, E as F}}` -> a::b, a::c::D, a::c::E: whole paths, so resolution can follow
    `crate::`/`self::`/`super::` instead of matching every segment as a file name (ADR-057)."""
    if node is None:
        return []
    join = (lambda p: f"{prefix}::{p}" if prefix else p)
    if node.type == "use_as_clause":
        return _rust_use_paths(node.child_by_field_name("path"), source_bytes, prefix)
    if node.type == "use_wildcard":
        inner = node.named_children[0] if node.named_child_count else None
        return [join(_node_text(inner, source_bytes).strip())] if inner is not None else ([prefix] if prefix else [])
    if node.type == "scoped_use_list":
        path = node.child_by_field_name("path")
        base = join(_node_text(path, source_bytes).strip()) if path is not None else prefix
        return _rust_use_paths(node.child_by_field_name("list"), source_bytes, base)
    if node.type == "use_list":
        out: list[str] = []
        for child in node.named_children:
            if child.type == "self":
                if prefix:
                    out.append(prefix)
            else:
                out.extend(_rust_use_paths(child, source_bytes, prefix))
        return out
    return [join(_node_text(node, source_bytes).strip())]


_PY_FROM_IMPORT_RE = re.compile(
    r"^from\s+(\.+[A-Za-z0-9_.]*|[A-Za-z_][A-Za-z0-9_.]*)\s+import\s+(.+)$",
    re.DOTALL,
)
_PY_REL_SYM_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PY_ALIASED_SYM_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\s+as\s+[A-Za-z_][A-Za-z0-9_]*)?")
_QUOTED_IMPORT_RE = re.compile(r"['\"]([^'\"]+)['\"]")
_IDENT_IMPORT_RE = re.compile(r"\.?[A-Za-z_][A-Za-z0-9_./]*")
_IMPORT_STOPWORDS = frozenset({"import", "from", "as", "use", "include", "require"})

# Languages whose grammar has no import/use/mod nodes at all.
_NO_IMPORT_SPEC_IDS = frozenset(
    id(LANGUAGE_SPECS[lang]) for lang in ("ruby", "lua", "bash")
)

# Byte substrings that must appear in a subtree for an import node of that spec to exist
# inside it (checked via C-level `bytes.find` before descending into function/struct bodies).
# PHP `use` is case-insensitive, so it omits byte pruning.
_IMPORT_MARKERS_BY_TYPES: dict[tuple[str, ...], tuple[bytes, ...]] = {
    ("preproc_include",): (b"include",),
    ("import_statement", "import_from_statement"): (b"import",),
    ("import_statement",): (b"import",),
    ("import_spec",): (b"import",),
    ("use_declaration",): (b"use", b"mod"),
    ("import_declaration",): (b"import",),
    ("using_directive",): (b"using",),
    ("import_header",): (b"import",),
    ("import_statement", "import_declaration", "use_declaration"): (b"import", b"use", b"mod"),
}


def _extract_import_strings(node_type: str, text: str, imports: list[str]) -> None:
    if node_type == "import_from_statement":
        m_from = _PY_FROM_IMPORT_RE.match(text)
        if m_from:
            mod = m_from.group(1)
            syms_raw = m_from.group(2)
            if mod.rstrip(".") == "":
                for sym in _PY_REL_SYM_RE.findall(syms_raw):
                    if sym != "as":
                        imports.append(f"{mod}{sym}")
            else:
                imports.append(mod)
                for sym in _PY_ALIASED_SYM_RE.findall(syms_raw):
                    imports.append(f"={mod}.{sym.split()[0]}")
            return
    if "'" in text or '"' in text:
        quoted = _QUOTED_IMPORT_RE.findall(text)
        if quoted:
            imports.extend(quoted)
            return
    for m in _IDENT_IMPORT_RE.findall(text):
        if m not in _IMPORT_STOPWORDS:
            imports.append(m)


def _has_import_marker(
    source_bytes: bytes,
    start: int,
    end: int,
    markers: tuple[bytes, ...],
) -> bool:
    find = source_bytes.find
    if len(markers) == 1:
        return find(markers[0], start, end) != -1
    return any(find(m, start, end) != -1 for m in markers)


def _collect_imports(root: Node, source_bytes: bytes, spec: LanguageSpec) -> list[str]:
    """Imported module names; `=pkg.mod` marks a `from pkg import mod` member (exact match only)."""
    if id(spec) in _NO_IMPORT_SPEC_IDS:
        return []
    import_types = spec.import_types
    markers = _IMPORT_MARKERS_BY_TYPES.get(import_types)
    if markers is None and not import_types:
        markers = (b"use", b"mod")
    if markers is not None and not _has_import_marker(source_bytes, root.start_byte, root.end_byte, markers):
        return []

    imports: list[str] = []
    single_marker = markers[0] if markers is not None and len(markers) == 1 else None
    find = source_bytes.find
    # Go `import ( "fmt" )` keeps `import_spec` inside `import_spec_list`, which lacks `import`.
    has_import_spec = "import_spec" in import_types

    cursor = root.walk()
    reached_root = False
    while not reached_root:
        cur = cursor.node
        if cur.is_named:
            ctype = cur.type
            if ctype == "use_declaration":
                imports.extend(_rust_use_paths(cur.child_by_field_name("argument"), source_bytes))
            elif ctype == "mod_item" and cur.child_by_field_name("body") is None:
                name_node = cur.child_by_field_name("name")
                if name_node is not None:  # `mod foo;` loads foo.rs / foo/mod.rs beside this module
                    imports.append(f"self::{_node_text(name_node, source_bytes).strip()}")
            elif ctype in import_types:
                _extract_import_strings(ctype, _node_text(cur, source_bytes).strip(), imports)
            elif (
                cur.named_child_count
                and (
                    markers is None
                    or (has_import_spec and ctype == "import_spec_list")
                    or (
                        find(single_marker, cur.start_byte, cur.end_byte) != -1
                        if single_marker is not None
                        else _has_import_marker(source_bytes, cur.start_byte, cur.end_byte, markers)
                    )
                )
                and cursor.goto_first_child()
            ):
                continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                reached_root = True
                break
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
        parser = load_parser(language)
    except (LookupError, ValueError, RuntimeError, ImportError):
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
    py_types = receiver_types(root, source_bytes) if language == "python" else {}

    def _walk(node: Node, class_stack: list[str]) -> None:
        if node.type == "impl_item":
            owner = _extract_name(node, source_bytes)
            owner = re.sub(r"<.*", "", owner or "").strip()
            for child in node.children:
                _walk(child, [*class_stack, owner] if owner else class_stack)
            return
        symbol_kind: str | None = None
        start_node, macro_sig, name = node, None, None
        if (
            language in _C_LANGS
            and node.type == "compound_statement"
            and node.parent is not None
            and node.parent.type in _C_TOP
        ):
            prev = node.prev_named_sibling
            name = _c_macro_call_name(prev, source_bytes)
            if name and prev is not None:
                symbol_kind, start_node = "function", prev
                macro_sig = _normalize_ws(_node_text(prev, source_bytes)).rstrip(";")
        elif node.type in spec.class_types:
            symbol_kind = "class"
        elif node.type in spec.interface_types:
            symbol_kind = "interface"
        elif node.type in spec.enum_types:
            symbol_kind = "enum"
        elif node.type in spec.function_types:
            symbol_kind = "method" if class_stack else "function"
        if (
            symbol_kind in ("class", "enum")
            and node.type.endswith("_specifier")
            and node.child_by_field_name("body") is None
        ):
            symbol_kind = None  # C/C++ `struct node *next`: a use of the type, not its definition

        if symbol_kind is not None:
            if macro_sig is not None:
                pass  # name found above
            elif language in _JS_LANGS and node.type in _JS_FUNC_EXPR and node.child_by_field_name("name") is None:
                bound = _js_bound_name(node, source_bytes)
                if bound is not None:
                    name, start_node = bound
                    body = node.child_by_field_name("body") or node
                    macro_sig = _normalize_ws(
                        source_bytes[start_node.start_byte : body.start_byte].decode("utf-8", errors="replace")
                    ).rstrip(" {")
            elif language in _C_LANGS and node.type == "function_definition" and not _declares_function(node):
                name = None if _inside_c_function(node) else _c_macro_definition_name(node, source_bytes)
            elif language in _C_LANGS and node.type == "function_definition" and (
                test_name := _c_test_macro_name(node, source_bytes)
            ):
                name = test_name
            else:
                name = _extract_name(node, source_bytes)
            owner = _go_receiver_type(node, source_bytes) if node.type == "method_declaration" else None
            if owner and not class_stack:
                symbol_kind = "method"  # Go `func (r *Repo) Load()` belongs to Repo
            if name:
                scope = [*class_stack, owner] if owner and not class_stack else class_stack
                qual_name = ".".join([*scope, name]) if scope else name
                if id_prefix:
                    qual_name = f"{id_prefix}.{qual_name}"
                node_id = f"{branch}:{rel_path}::{qual_name}"
                if node_id in seen_ids:
                    # Same name defined again: suffix the line. Several same-named
                    # symbols can share a line (e.g. `xs.map(f => ...).filter(f => ...)`
                    # in JS/TS), so fall back to line:column, then a counter.
                    base_id = node_id
                    row, col = start_node.start_point
                    node_id = f"{base_id}@{row + 1}"
                    if node_id in seen_ids:
                        node_id = f"{base_id}@{row + 1}:{col + 1}"
                    n = 2
                    while node_id in seen_ids:
                        node_id = f"{base_id}@{row + 1}:{col + 1}#{n}"
                        n += 1
                seen_ids.add(node_id)

                sig_text = macro_sig or _extract_signature_text(node, source_bytes, spec)
                full_text = source_bytes[start_node.start_byte : node.end_byte].decode("utf-8", errors="replace")
                # Normalize internal blank lines slightly while preserving code semantics
                body_norm = "\n".join(line.rstrip() for line in full_text.splitlines()).strip()

                extraction.nodes.append(
                    CodeNodeInput(
                        id=node_id,
                        branch=branch,
                        kind=symbol_kind,
                        name=name,
                        signature=sig_text,
                        start_line=start_node.start_point[0] + 1,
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
                    calls = _collect_calls(node, source_bytes, spec, py_types)
                    for callee, receiver, head, rtype in dict.fromkeys(calls):
                        # `def get(self): return self.db.get()`: same name, but another symbol when
                        # the receiver's type says so
                        if callee != name or rtype:
                            extraction.raw_edges.append(
                                RawEdgeRef(
                                    src_id=node_id,
                                    target_name=callee,
                                    edge_type="CALLS",
                                    src_file=rel_path,
                                    on_object=receiver in ("object", "read"),
                                    receiver=head if receiver == "object" else "",
                                    bare=receiver == "bare",
                                    type_qualifier=head[2:] if language == "rust" and head.startswith("::") else "",
                                    receiver_type=rtype,
                                    is_read=receiver == "read",
                                )
                            )

                if symbol_kind in ("class", "interface"):
                    for child in node.children:
                        _walk(child, [*class_stack, name])
                    return

        for child in node.children:
            _walk(child, class_stack)

    try:
        _walk(root, [])
    except RecursionError:
        # a generated or minified file nested thousands of levels deep: keep the symbols found
        # so far instead of failing the whole index over one file
        pass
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
    """Extract structural nodes, edge references and data/AI references from a discovered file."""
    if item.abs_path.suffix.lower() == ".pdf":
        return extract_pdf_doc(branch=branch, rel_path=item.rel_path, abs_path=item.abs_path)

    text = item.abs_path.read_text(encoding="utf-8", errors="replace")
    extraction = _extract_text(branch, item, text)
    refs = scan_data_refs(text, language=item.language, file_kind=item.kind)
    if refs:
        if item.kind == "code":
            # `CREATE TABLE` inside a string: a table node like the ones from `.sql` files
            extraction.nodes.extend(
                table_nodes_from_refs(branch, item.rel_path, refs, {n.id for n in extraction.nodes})
            )
        extraction.data_refs = attach_holders(refs, extraction.nodes, f"{branch}:{item.rel_path}::<file>")
    return extraction


def _extract_text(branch: str, item: DiscoveredFile, text: str) -> FileExtraction:
    if item.kind == "notebook":
        return extract_notebook(branch=branch, rel_path=item.rel_path, source_text=text)

    if item.kind == "schema":
        return extract_sql_schema(branch=branch, rel_path=item.rel_path, source_text=text)

    if item.kind == "doc":
        plain = item.abs_path.suffix.lower() not in {".md", ".markdown"}
        return extract_markdown_doc(branch=branch, rel_path=item.rel_path, source_text=text, plain=plain)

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
