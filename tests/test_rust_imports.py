"""Rust `use` paths resolve through crate::, self::, super::, `mod foo;` and workspace crates (ADR-057)."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def test_rust_use_paths_resolve_to_module_files(tmp_path: Path) -> None:
    def w(rel: str, text: str) -> None:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    w("core/Cargo.toml", '[package]\nname = "my-core"\nversion = "0.1.0"\n')
    w("core/src/lib.rs", "pub mod util;\n")
    w("core/src/util.rs", "pub fn shared() {}\n")
    w("app/Cargo.toml", '[package]\nname = "app"\nversion = "0.1.0"\n')
    w("app/src/lib.rs", "mod runtime;\n")
    w("app/src/runtime/mod.rs", "pub mod task;\nmod handle;\n")
    w("app/src/runtime/handle.rs", "pub struct Handle;\n")
    w("app/src/runtime/task/mod.rs", "pub struct Id;\n")
    w("app/src/runtime/task/state.rs", "pub fn state() {}\n")  # same stem decoy elsewhere below
    w("app/src/other/task.rs", "pub fn decoy() {}\n")
    w(
        "app/src/runtime/spawn.rs",
        "use crate::runtime::task::{self, Id};\nuse super::handle::Handle;\nuse my_core::util::shared;\n"
        "use std::sync::Arc;\nmod detail;\npub fn spawn() { shared(); }\n",
    )
    w("app/src/runtime/spawn/detail.rs", "pub fn inner() {}\n")
    index_repository(tmp_path, full=True, enable_vec=False)

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT e.src_id, e.dst_id, e.confidence FROM code_edges e WHERE e.edge_type = 'IMPORTS'"
        ).fetchall()
    def path(nid: str) -> str:
        return nid.split(":", 1)[1].split("::", 1)[0]

    from_spawn = {(path(d), c) for s, d, c in rows if path(s) == "app/src/runtime/spawn.rs"}
    assert from_spawn == {
        ("app/src/runtime/task/mod.rs", "EXTRACTED"),
        ("app/src/runtime/handle.rs", "EXTRACTED"),
        ("core/src/util.rs", "EXTRACTED"),
        ("app/src/runtime/spawn/detail.rs", "EXTRACTED"),
    }, from_spawn
    from_mod = {path(d) for s, d, _ in rows if path(s) == "app/src/runtime/mod.rs"}
    assert from_mod == {"app/src/runtime/task/mod.rs", "app/src/runtime/handle.rs"}, from_mod
    assert {path(d) for s, d, _ in rows if path(s) == "app/src/lib.rs"} == {"app/src/runtime/mod.rs"}


def test_type_qualified_calls_reach_only_that_type(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text("mod a;\nmod b;\n", encoding="utf-8")
    (tmp_path / "src/a.rs").write_text(
        "pub struct Foo;\nimpl Foo {\n    pub fn new() -> Self { Self::build() }\n    fn build() -> Self { Foo }\n}\n",
        encoding="utf-8",
    )
    (tmp_path / "src/b.rs").write_text(
        "use crate::a::Foo;\npub struct Bar;\nimpl Bar { pub fn new() -> Self { Bar } }\n"
        "pub fn main() { let v: Vec<u8> = Vec::new(); let f = Foo::new(); }\n",
        encoding="utf-8",
    )
    index_repository(tmp_path, full=True, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT src_id, dst_id FROM code_edges WHERE edge_type = 'CALLS'"
        ).fetchall()
    calls = {(s.rsplit("::", 1)[1], d.split(":", 1)[1]) for s, d in rows}
    # Foo::new goes to Foo.new only; Vec::new (outside the repo) does not land on Bar.new
    assert {d for s, d in calls if s == "main"} == {"src/a.rs::Foo.new"}, calls
    assert ("Foo.new", "src/a.rs::Foo.build") in calls, calls
