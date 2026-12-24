"""Types of Python receivers: which class `db` is in `db.get_memory()` (ADR-090).

`x.foo()` used to be linked only to a `foo` of the same file or of an imported one, so a method
inherited from a base class in a third file was lost: 186 of the 247 real calls that the graph of
this project missed. Two halves, because extraction sees one file at a time:

- `receiver_types` (extraction) writes, for each call or attribute read on an object, a small
  *type expression* from what the file says: `CognoiaDB` (annotation, `self`), `open_db()` (what
  a call returns), `QuestBoard.get()` (what a method returns), `super:Child`.
- `TypeResolver` (resolution) reads that expression against the graph: the class node, its bases
  (from the stored signature `class A(B, C)`), and return annotations (`-> CognoiaDB`).

Only what is written counts. A name that gets two different types in one function has none, and
an expression that does not lead to one class of the repository falls back to the old rules.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from tree_sitter import Node

from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.storage.db import CognoiaDB

_IDENT = re.compile(r"[A-Za-z_]\w*")
_FUNC_TYPES = ("function_definition", "lambda")
_PROPERTY = re.compile(r"@(?:functools\.)?(?:cached_)?property\b")
_RETURNS = re.compile(r"\)\s*->\s*(.+?)\s*:?\s*$", re.DOTALL)
_BASES = re.compile(r"\bclass\s+\w+\s*(?:\[[^\]]*\]\s*)?\((.*)\)\s*:?\s*$", re.DOTALL)
_ABSTRACT = re.compile(r"\b(?:Protocol|ABC)\b")
_MAX_OVERRIDES = 5  # a method redefined in more subclasses than this says little about one call
_MAX_STEPS = 4  # `a.b().c().d()`: longer chains are not followed
SUPER = "super:"


def _split_top(text: str, sep: str) -> list[str]:
    """Split on `sep` outside brackets: `A[B, C], D` -> `A[B, C]`, `D`."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    return [p.strip() for p in (*parts, text[start:]) if p.strip()]


def annotation_class(text: str) -> str | None:
    """The one class an annotation names: `db.CognoiaDB | None` -> `CognoiaDB`; None for
    containers, unions of two classes and anything else that is not a single class."""
    text = text.strip().strip("'\"").strip()
    options = [p for p in _split_top(text, "|") if p != "None"]
    if len(options) != 1:
        return None
    text = options[0]
    if m := re.fullmatch(r"(?:\w+\.)*(Optional|Annotated)\[(.*)\]", text, re.DOTALL):
        inner = _split_top(m.group(2), ",")
        return annotation_class(inner[0]) if inner else None
    last = text.rsplit(".", 1)[-1]
    return last if _IDENT.fullmatch(last) and last != "None" else None


# ---- extraction ----------------------------------------------------------------------------


class _Scope:
    """Names of one function: type expressions, and the names whose type is not one thing."""

    def __init__(self, parent: _Scope | None = None) -> None:
        self.types: dict[str, str] = dict(parent.types) if parent else {}
        self.known: set[str] = set(parent.known) if parent else set()  # assigned here or outside

    def shadow(self, name: str) -> None:
        self.types.pop(name, None)
        self.known.add(name)

    def assign(self, name: str, expr: str | None) -> None:
        if name not in self.known:
            self.known.add(name)
            if expr:
                self.types[name] = expr
        elif self.types.get(name) != expr:
            self.types.pop(name, None)


class _Collector:
    def __init__(self, source: bytes) -> None:
        self.source = source
        self.out: dict[int, str] = {}

    def text(self, node: Node) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")

    def expr(self, node: Node | None, scope: _Scope, attrs: dict[str, str], owner: str) -> str | None:
        """Type expression of the value `node` evaluates to."""
        while node is not None and node.type in ("await", "parenthesized_expression") and node.named_children:
            node = node.named_children[0]
        if node is None:
            return None
        if node.type == "identifier":
            name = self.text(node)
            if name in scope.known:
                return scope.types.get(name)
            return name if name[:1].isupper() or name[:2].lstrip("_")[:1].isupper() else None  # a class
        if node.type == "attribute":
            attr = self.text(node.child_by_field_name("attribute"))
            base = self.expr(node.child_by_field_name("object"), scope, attrs, owner)
            if base == owner and attr in attrs:
                return attrs[attr] or None
            return self._step(base, attr)
        if node.type == "call":
            func = node.child_by_field_name("function")
            if func is None:
                return None
            if func.type == "identifier":
                name = self.text(func)
                if name == "super" and owner:
                    return SUPER + owner
                return None if name in scope.known else f"{name}()"
            if func.type == "attribute":
                base = self.expr(func.child_by_field_name("object"), scope, attrs, owner)
                return self._step(base, self.text(func.child_by_field_name("attribute")) + "()")
            return None
        if node.type == "boolean_operator" and node.child_count == 3 and self.text(node.children[1]) == "or":
            return self.expr(node.children[0], scope, attrs, owner) or self.expr(node.children[2], scope, attrs, owner)
        return None

    @staticmethod
    def _step(base: str | None, step: str) -> str | None:
        return f"{base}.{step}" if base and base.count(".") < _MAX_STEPS else None

    def params(self, func: Node, scope: _Scope, owner: str) -> None:
        first = True
        for p in getattr(func.child_by_field_name("parameters"), "named_children", []):
            name_node = p if p.type == "identifier" else p.child_by_field_name("name")
            if name_node is None and p.named_child_count:
                name_node = p.named_children[0]
            if name_node is None or name_node.type != "identifier":
                if name_node is not None and name_node.type.endswith("splat_pattern"):
                    scope.shadow(self.text(name_node).lstrip("*"))
                continue
            name = self.text(name_node)
            annotated = p.child_by_field_name("type")
            scope.shadow(name)
            if first and owner:
                scope.types[name] = owner
            elif annotated is not None and (cls := annotation_class(self.text(annotated))):
                scope.types[name] = cls
            first = False

    def bind(self, node: Node, scope: _Scope, attrs: dict[str, str], owner: str) -> None:
        """Record what `node` (a statement or clause) assigns."""
        if node.type in ("assignment", "named_expression"):
            left = node.child_by_field_name("left") or node.child_by_field_name("name")
            right = node.child_by_field_name("right") or node.child_by_field_name("value")
            declared = node.child_by_field_name("type")
            if left is None:
                return
            if left.type != "identifier":
                self._shadow_all(left, scope)
                return
            if declared is not None:
                scope.assign(self.text(left), annotation_class(self.text(declared)))
            elif right is not None and right.type != "none":  # `x = None`, then the real value
                scope.assign(self.text(left), self.expr(right, scope, attrs, owner))
        elif node.type == "as_pattern":  # `with open_db() as db`
            alias = node.child_by_field_name("alias")
            if alias is not None:
                name = alias.named_children[0] if alias.named_child_count else alias
                if name.type == "identifier" or alias.child_count == 0:
                    value = node.named_children[0]
                    scope.assign(self.text(alias), self.expr(value, scope, attrs, owner))
                else:
                    self._shadow_all(alias, scope)
        elif node.type in ("for_statement", "for_in_clause") and (left := node.child_by_field_name("left")):
            self._shadow_all(left, scope)

    def _shadow_all(self, target: Node, scope: _Scope) -> None:
        if target.type == "identifier":
            scope.shadow(self.text(target))
        elif target.type in ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "as_pattern_target"):
            for child in target.named_children:
                self._shadow_all(child, scope)

    def function(self, func: Node, owner: str, attrs: dict[str, str], outer: _Scope | None) -> _Scope:
        """Types of `func`'s names; records the receivers inside it, nested functions included."""
        scope = _Scope(outer)
        self.params(func, scope, owner)
        body = func.child_by_field_name("body")
        nodes = list(_own_nodes(body)) if body is not None else []
        owner_here = owner or (outer is not None and outer.types.get("<owner>")) or ""
        if owner_here:
            scope.types["<owner>"] = owner_here
        for node in nodes:
            self.bind(node, scope, attrs, owner_here)
        for node in nodes:
            if node.type == "attribute":
                base = self.expr(node.child_by_field_name("object"), scope, attrs, owner_here)
                if base:
                    self.out[node.id] = base
            elif node.type in _FUNC_TYPES:
                self.function(node, "", attrs, scope)
        return scope

    def class_attrs(self, methods: list[tuple[Node, str]], block: Node, owner: str) -> dict[str, str]:
        """`self.x` -> type expression, from class annotations and `self.x = ...` in the methods.
        Two different types for one attribute: "" (known to exist, type unknown)."""
        attrs: dict[str, str] = {}

        def put(name: str, expr: str | None) -> None:
            attrs[name] = (expr or "") if attrs.get(name) in (None, expr or "") else ""

        for stmt in block.named_children:
            node = stmt.named_children[0] if stmt.type == "expression_statement" and stmt.named_child_count else stmt
            left = node.child_by_field_name("left") if node.type == "assignment" else None
            if left is not None and left.type == "identifier":
                declared = node.child_by_field_name("type")
                put(self.text(left), annotation_class(self.text(declared)) if declared is not None else None)
        for func, first in methods:
            if not first:
                continue
            scope = _Scope()
            self.params(func, scope, owner)
            for node in _own_nodes(func.child_by_field_name("body")):
                if node.type != "assignment":
                    self.bind(node, scope, attrs, owner)
                    continue
                left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
                if left is None or left.type != "attribute" or self.text(left.child_by_field_name("object")) != first:
                    self.bind(node, scope, attrs, owner)
                    continue
                declared = node.child_by_field_name("type")
                name = self.text(left.child_by_field_name("attribute"))
                if declared is not None:
                    attrs[name] = annotation_class(self.text(declared)) or ""
                elif right is not None and right.type != "none":
                    put(name, self.expr(right, scope, attrs, owner))
                else:
                    attrs.setdefault(name, "")
        return attrs

    def block(self, node: Node) -> None:
        """Walk module and class bodies, handing each function to `function`."""
        for child in node.named_children:
            target = child.child_by_field_name("definition") if child.type == "decorated_definition" else child
            if target is None:
                continue
            if target.type == "function_definition":
                self.function(target, "", {}, None)
            elif target.type == "class_definition":
                self.class_body(target)
            elif target.type in ("if_statement", "try_statement", "block", "else_clause", "except_clause"):
                self.block(target)

    def class_body(self, node: Node) -> None:
        body, name_node = node.child_by_field_name("body"), node.child_by_field_name("name")
        if body is None or name_node is None:
            return
        owner = self.text(name_node)
        methods: list[tuple[Node, str]] = []  # (function, name of its self/cls, "" for a staticmethod)
        for child in body.named_children:
            target = child.child_by_field_name("definition") if child.type == "decorated_definition" else child
            if target is None:
                continue
            if target.type == "class_definition":
                self.class_body(target)
            elif target.type == "function_definition":
                static = target is not child and "@staticmethod" in self.text(child)[: target.start_byte - child.start_byte]
                params = target.child_by_field_name("parameters")
                first = params.named_children[0] if params is not None and params.named_child_count else None
                methods.append((target, "" if static or first is None or first.type != "identifier" else self.text(first)))
        attrs = self.class_attrs(methods, body, owner)
        for func, first in methods:
            self.function(func, owner if first else "", attrs, None)


def _own_nodes(body: Node | None) -> Iterable[Node]:
    """Nodes of a function body in source order; nested functions are yielded, not entered."""
    stack = [body] if body is not None else []
    while stack:
        cur = stack.pop()
        yield cur
        if cur.type not in _FUNC_TYPES and cur.type != "class_definition":
            stack.extend(reversed(cur.named_children))


def receiver_types(root: Node, source: bytes) -> dict[int, str]:
    """tree-sitter id of each `obj.attr` node -> type expression of `obj`, where the file says it."""
    collector = _Collector(source)
    collector.block(root)
    return collector.out


# ---- resolution ----------------------------------------------------------------------------


class TypeResolver:
    """Follows type expressions through the classes and signatures stored in the graph."""

    def __init__(
        self,
        db: CognoiaDB,
        by_name: dict[str, list[str]],
        kind_of: dict[str, str],
        file_of: dict[str, str],
        imported: dict[str, set[str]],
    ) -> None:
        self.db, self.by_name, self.kind_of, self.file_of, self.imported = db, by_name, kind_of, file_of, imported
        self._signatures: dict[str, str] = {}
        self._mro: dict[str, tuple[list[str], bool]] = {}
        self._exprs: dict[tuple[str, str], str | None] = {}
        self._children: dict[str, list[str]] | None = None  # class -> every class below it

    def signature(self, node_id: str) -> str:
        if node_id not in self._signatures:
            row = self.db.struct_conn.execute("SELECT signature FROM code_nodes WHERE id = ?", (node_id,)).fetchone()
            self._signatures[node_id] = (row[0] if row else "") or ""
        return self._signatures[node_id]

    def _find(self, name: str, src_file: str, kind: str) -> str | None:
        """The `kind` called `name` that `src_file` can see: its own, an imported one, or one that
        an imported file re-exports. None when there is none, or more than one at that distance."""
        cands = [
            c for c in self.by_name.get(name, ())
            if self.kind_of.get(c) == kind and self.file_of[c].endswith((".py", ".pyi"))
        ]
        if not cands:
            return None
        direct = self.imported.get(src_file, set())
        second_hand = {f for d in direct for f in self.imported.get(d, ()) if not is_test_path(f)}
        for reach in ({src_file}, direct, second_hand):
            hits = [c for c in cands if self.file_of[c] in reach]
            if hits:
                return hits[0] if len(hits) == 1 else None
        return None

    def mro(self, class_id: str) -> tuple[list[str], bool]:
        """(the class and its bases, in lookup order; whether every base is in the graph)."""
        if class_id in self._mro:
            return self._mro[class_id]
        self._mro[class_id] = ([class_id], True)  # a class that inherits from itself ends here
        m = _BASES.search(self.signature(class_id))
        order, complete = [class_id], True
        for base in _split_top(m.group(1), ",") if m else []:
            name = base.split("[", 1)[0].rsplit(".", 1)[-1].strip()
            if "=" in base or name in ("object", "Generic", "Protocol", "ABC"):
                continue
            base_id = self._find(name, self.file_of.get(class_id, ""), "class")
            if base_id is None:
                complete = False
                continue
            up, up_complete = self.mro(base_id)
            complete &= up_complete
            order = [c for c in order if c not in up] + up  # diamond: the shared base comes last
        self._mro[class_id] = (order, complete)
        return self._mro[class_id]

    def method(self, class_id: str, name: str, *, skip_own: bool = False) -> str | None:
        """Node of the method `name` as looked up on `class_id`."""
        for cls in self.mro(class_id)[0][1 if skip_own else 0 :]:
            if self.kind_of.get(f"{cls}.{name}") == "method":
                return f"{cls}.{name}"
        return None

    def overrides(self, expr: str, name: str, src_file: str) -> list[str]:
        """The same method redefined in subclasses of the receiver's class: `self.run()` in a base
        class may land in any of them. None when there are too many to mean anything."""
        cls = self.class_of(expr, src_file)
        if cls is None or expr.startswith(SUPER):
            return []
        if self._children is None:
            self._children = {}
            for ids in list(self.by_name.values()):
                for c in ids:
                    if self.kind_of.get(c) == "class" and self.file_of[c].endswith((".py", ".pyi")):
                        for base in self.mro(c)[0][1:]:
                            self._children.setdefault(base, []).append(c)
        hits = [f"{c}.{name}" for c in self._children.get(cls, ()) if self.kind_of.get(f"{c}.{name}") == "method"]
        return hits if len(hits) <= _MAX_OVERRIDES else []

    def is_property(self, node_id: str) -> bool:
        return bool(_PROPERTY.search(self.signature(node_id)))

    def _returned(self, func_id: str, owner: str = "") -> str | None:
        """Class returned by a function: `-> X`, `-> Self`, or what a context manager yields."""
        sig = self.signature(func_id)
        m = _RETURNS.search(sig)
        if m is None:
            return None
        text = m.group(1).strip().strip("'\"")
        if "contextmanager" in sig and (y := re.fullmatch(r"(?:\w+\.)*(?:Async)?(?:Iterator|Generator|Iterable)\[(.*)\]", text)):
            text = _split_top(y.group(1), ",")[0]
        name = annotation_class(text)
        if name is None:
            return None
        return owner or None if name == "Self" else self._find(name, self.file_of.get(func_id, ""), "class")

    def class_of(self, expr: str, src_file: str) -> str | None:
        """Class node a type expression leads to, seen from `src_file`; None when it does not."""
        key = (expr, src_file)
        if key not in self._exprs:
            self._exprs[key] = self._class_of(expr, src_file)
        return self._exprs[key]

    def _class_of(self, expr: str, src_file: str) -> str | None:
        head, *steps = expr.removeprefix(SUPER).split(".")
        name = head.removesuffix("()")
        cur = self._find(name, src_file, "class")
        if cur is None and head != name and (func := self._find(name, src_file, "function")):
            cur = self._returned(func)
        for i, step in enumerate(steps):
            if cur is None:
                return None
            found = self.method(cur, step.removesuffix("()"), skip_own=i == 0 and expr.startswith(SUPER))
            if found is None or step.endswith("()") == self.is_property(found):
                return None
            cur = self._returned(found, cur)
        return cur

    def target(self, expr: str, name: str, src_file: str) -> tuple[str | None, bool]:
        """(method node of `<expr>.name`, whether that settles the call). It does not when the
        class is unknown or inherits from outside the graph, nor for a `Protocol` or `ABC`, whose
        method is only a declaration: the implementations are still looked for by name."""
        cls = self.class_of(expr, src_file)
        if cls is None:
            return None, False
        complete = self.mro(cls)[1]
        found = self.method(cls, name, skip_own=expr.startswith(SUPER) and "." not in expr)
        if found is None:
            return None, complete
        return found, not _ABSTRACT.search(self.signature(found.rpartition(".")[0]))
