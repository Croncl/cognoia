"""What extraction produces for one file: nodes, unresolved references and direct edges.

Kept apart from `extract` so the SQL/document extractors (`sql_docs`) and the edge
resolver can use these records without importing the tree-sitter extractor.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cognoia.ast_engine.data_refs import DataRef
from cognoia.storage.db import CodeEdgeInput, CodeNodeInput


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
    # CALLS only: `Foo::new()` (Rust): the type before `::`, so the call reaches `Foo.new` and not
    # every `new` in reach; `Vec::new()` reaches nothing in the repo (ADR-057).
    type_qualifier: str = ""


@dataclass
class FileExtraction:
    nodes: list[CodeNodeInput] = field(default_factory=list)
    raw_edges: list[RawEdgeRef] = field(default_factory=list)
    direct_edges: list[CodeEdgeInput] = field(default_factory=list)
    data_refs: list[DataRef] = field(default_factory=list)  # tables, models and AI libraries (ADR-050)
