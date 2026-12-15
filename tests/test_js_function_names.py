"""JS/TS function expressions take the name they are bound to (ADR-057)."""

from pathlib import Path

import pytest

from cognoia.ast_engine.extract import extract_code_source
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB

SRC = """const A = () => { return 1; };
export const B = (x: number) => x + 1;
export const C: Fn = (n) => { return n; };
function D() { return A(); }
const E = function () { return B(1); };
class K { h = () => C(2); m() {} }
obj.prop = () => 2;
const o = { k: () => D() };
const M = React.memo((p) => p);
const Y = (() => 1) as Fn;
const r = sent.map(f => f.x).filter(f => f.ok);
"""


@pytest.mark.parametrize("language", ["javascript", "typescript", "tsx"])
def test_bound_function_expressions_are_named(language: str) -> None:
    src = SRC.replace(": number", "").replace(": Fn", "").replace(" as Fn", "") if language == "javascript" else SRC
    ex = extract_code_source(branch="b", rel_path="a.ts", language=language, source_text=src)
    names = {n.name: n for n in ex.nodes if n.kind != "file"}
    assert {"A", "B", "C", "D", "E", "K", "h", "m", "prop", "k", "M", "Y"} <= set(names)
    assert names["h"].kind == "method"
    assert names["B"].signature.startswith("B = (x")
    # inline callbacks are no symbol: before, `f => f.x` became a function named after its parameter
    assert "f" not in names
    calls = {(e.src_id.rsplit("::", 1)[1], e.target_name) for e in ex.raw_edges if e.edge_type == "CALLS"}
    assert {("D", "A"), ("E", "B"), ("K.h", "C"), ("k", "D")} <= calls


def test_callback_passed_to_an_ordinary_call_is_not_named_after_the_result() -> None:
    src = "const unsubscribe = store.subscribe(() => { render(); });\n"
    ex = extract_code_source(branch="b", rel_path="a.js", language="javascript", source_text=src)
    assert [n.name for n in ex.nodes if n.kind != "file"] == []


def test_workspace_packages_and_tsconfig_aliases_resolve(tmp_path: Path) -> None:
    def w(rel: str, text: str) -> None:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    w("packages/common/package.json", '{"name": "@acme/common", "main": "./dist/index.js"}')
    w("packages/common/src/index.ts", "export const clamp = (x: number) => x;\n")
    w("packages/common/src/colors.ts", "export const tint = (c: string) => c;\n")
    w("tsconfig.json", '{\n  // comments and trailing commas are allowed\n  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./app/*"],},},\n}')
    w("app/util.ts", "export function helper() { return 1; }\n")
    w("lib/common.ts", "export const decoy = () => 0;\n")  # same stem as the package: must not be guessed
    w(
        "app/main.ts",
        'import { clamp } from "@acme/common";\nimport { tint } from "@acme/common/colors";\n'
        'import { helper } from "@/util";\nimport { useState } from "react";\nimport { x } from "./util.js";\n'
        "export const run = () => clamp(tint(helper()));\n",
    )
    index_repository(tmp_path, full=True, enable_vec=False)

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT s.id, d.id FROM code_edges e JOIN code_nodes s ON s.id = e.src_id "
            "JOIN code_nodes d ON d.id = e.dst_id WHERE e.edge_type = 'IMPORTS'"
        ).fetchall()
    dsts = {d.split("::", 1)[0].split(":", 1)[1] for s, d in rows if "app/main.ts" in s}
    assert dsts == {"packages/common/src/index.ts", "packages/common/src/colors.ts", "app/util.ts"}, dsts
