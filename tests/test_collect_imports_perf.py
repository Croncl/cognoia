"""Tests for _collect_imports accuracy across languages and subtree pruning (perf)."""

from __future__ import annotations

import time

from cognoia.ast_engine.extract import (
    DEFAULT_SPEC,
    LANGUAGE_SPECS,
    LanguageSpec,
    _collect_imports,
    extract_code_source,
    load_parser,
)


def _imports_for(lang: str, src: bytes, spec: LanguageSpec | None = None) -> list[str]:
    tree = load_parser(lang).parse(src)
    return _collect_imports(tree.root_node, src, spec or LANGUAGE_SPECS[lang])


def test_collect_imports_handles_all_languages_and_edge_cases() -> None:
    assert _imports_for(
        "python",
        b"import os\nfrom pkg.sub import a, b as c\nfrom . import rel\nfrom ..up import x\n"
        b"def f():\n    import json\n    return 1\n",
    ) == ["os", "pkg.sub", "=pkg.sub.a", "=pkg.sub.b", ".rel", "..up", "=..up.x", "json"]

    assert _imports_for(
        "javascript",
        b'import foo from "./foo";\nimport { a } from "bar";\nfunction f() { return 1; }\n',
    ) == ["./foo", "bar"]

    assert _imports_for(
        "typescript",
        b'import type { T } from "./types";\nimport "./side";\nexport function f(): number { return 1; }\n',
    ) == ["./types", "./side"]

    assert _imports_for(
        "tsx",
        b'import React from "react";\nexport const C = () => <div />;\n',
    ) == ["react"]

    # Go grouped import_spec nodes sit inside import_spec_list (which itself lacks "import").
    assert _imports_for(
        "go",
        b'package main\nimport "fmt"\nimport (\n  "os"\n  alias "net/http"\n)\nfunc main() { fmt.Println(os.Args) }\n',
    ) == ["fmt", "os", "net/http"]

    # Rust: use_declaration, file-backed `mod helper;`, and nested `mod inline { use ... }`
    assert _imports_for(
        "rust",
        b"use std::io::{self, Read};\nmod helper;\nmod inline_mod {\n  use crate::foo::Bar;\n}\n"
        b"fn f() { use std::fmt; }\n",
    ) == ["std::io", "std::io::Read", "self::helper", "crate::foo::Bar", "std::fmt"]

    assert _imports_for(
        "java",
        b"import java.util.List;\nimport static java.lang.Math.PI;\nclass A { void f() {} }\n",
    ) == ["java.util.List", "static", "java.lang.Math.PI"]

    # C: top-level, inside #ifdef, hyphenated header, and inside a function body
    assert _imports_for(
        "c",
        b'#include <stdio.h>\n#include "local.h"\n#ifdef FOO\n#include <asm-generic/errno.h>\n#endif\n'
        b'void f() { #include "inner.inc"\n int x = 1; }\n',
    ) == ["stdio.h", "local.h", "asm", "generic/errno.h", "inner.inc"]

    assert _imports_for(
        "cpp",
        b'#include <vector>\n#include "hdr.hpp"\nnamespace ns { void f() {} }\n',
    ) == ["vector", "hdr.hpp"]

    assert _imports_for(
        "c_sharp",
        b"using System;\nusing Alias = System.IO.Path;\nclass C { void M() {} }\n",
    ) == ["using", "System", "using", "Alias", "System.IO.Path"]

    assert _imports_for("kotlin", b"import kotlin.collections.List\nfun main() {}\n") == ["kotlin.collections.List"]
    assert _imports_for("swift", b"import Foundation\nfunc f() {}\n") == ["Foundation"]
    assert _imports_for("scala", b"import scala.collection.mutable.{Map, Set}\nobject Main {}\n") == [
        "scala.collection.mutable.",
        "Map",
        "Set",
    ]

    # PHP `use` is case-insensitive (`USE` parses as namespace_use_declaration too)
    assert _imports_for("php", b"<?php\nuse Foo\\Bar;\nUSE Baz\\Qux as Q;\nfunction f() {}\n") == [
        "Foo",
        "Bar",
        "USE",
        "Baz",
        "Qux",
        "Q",
    ]

    assert _imports_for("ruby", b'require "json"\nclass A; def f; end; end\n') == []
    assert _imports_for("lua", b'local m = require("mod")\nfunction f() end\n') == []
    assert _imports_for("bash", b"source ./env.sh\nf() { echo hi; }\n") == []

    # Fallback DEFAULT_SPEC still works
    assert _imports_for("python", b"import sys\n", spec=DEFAULT_SPEC) == ["sys"]


def test_collect_imports_prunes_large_c_bodies_without_losing_includes() -> None:
    body = ";\n".join(f"  x += fn_{i}(a, b + {i})" for i in range(500))
    src = (
        '#include <linux/fs.h>\n#include "local.h"\n'
        + f"int big(int a, int b) {{\n  int x = 0;\n{body};\n  return x;\n}}\n" * 6
    )
    src_bytes = src.encode("utf-8")
    tree = load_parser("c").parse(src_bytes)

    t0 = time.perf_counter()
    for _ in range(20):
        imps = _collect_imports(tree.root_node, src_bytes, LANGUAGE_SPECS["c"])
    elapsed = time.perf_counter() - t0

    assert imps == ["linux/fs.h", "local.h"]
    # Without subtree pruning, 20 passes over ~50k AST nodes take ~1s; with pruning, <0.05s.
    assert elapsed < 0.25

    ext = extract_code_source(branch="main", rel_path="big.c", language="c", source_text=src)
    assert [(e.target_name, e.edge_type) for e in ext.raw_edges if e.edge_type == "IMPORTS"] == [
        ("linux/fs.h", "IMPORTS"),
        ("local.h", "IMPORTS"),
    ]
