"""What extraction produces for one file: nodes, unresolved references and direct edges.

Kept apart from `extract` so the SQL/document extractors (`sql_docs`) and the edge
resolver can use these records without importing the tree-sitter extractor.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from sys import intern

from cognoia.ast_engine.data_refs import DataRef
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput


@dataclass(slots=True)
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
    # CALLS only: `Foo::new()` (Rust): the type before `::`, so the call reaches `Foo.new` and not
    # every `new` in reach; `Vec::new()` reaches nothing in the repo (ADR-057).
    type_qualifier: str = ""
    # Python only: type expression of the receiver (`CognoiaDB`, `open_db()`), see `py_types` (ADR-090)
    receiver_type: str = ""
    # `obj.name` read without a call: an edge only if `name` turns out to be a property
    is_read: bool = False

    def __post_init__(self) -> None:
        # Held until resolution, ~10M of them on the Linux kernel: the same callee, file and
        # receiver names repeat across files, so each text is kept once (ADR-071).
        self.target_name = intern(self.target_name)
        self.src_file = intern(self.src_file)
        self.receiver = intern(self.receiver)
        self.type_qualifier = intern(self.type_qualifier)
        self.receiver_type = intern(self.receiver_type)

    def __reduce__(self) -> tuple[type, tuple]:
        # Rebuilt through __init__ when a worker's result is unpickled, so the interning above
        # also happens in the parent process; positional values, no field names per object.
        return (RawEdgeRef, tuple(getattr(self, name) for name in _RAW_EDGE_FIELDS))


_RAW_EDGE_FIELDS = tuple(f.name for f in fields(RawEdgeRef))


@dataclass
class FileExtraction:
    nodes: list[CodeNodeInput] = field(default_factory=list)
    raw_edges: list[RawEdgeRef] = field(default_factory=list)
    direct_edges: list[CodeEdgeInput] = field(default_factory=list)
    data_refs: list[DataRef] = field(default_factory=list)  # tables, models and AI libraries (ADR-050)
