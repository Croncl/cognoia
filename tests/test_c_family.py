"""C/C++ extraction and resolution (ADR-056): macro-defined functions are named by their
argument, macro calls inside a function are not symbols, `#include` resolves by path, a
`static` function never receives calls from another file, and among same-named candidates
the nearest directory wins."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.extract import extract_code_source
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def _names(rel: str, language: str, source: str) -> list[str]:
    ext = extract_code_source(branch="b", rel_path=rel, language=language, source_text=source)
    return sorted(n.id.split("::", 1)[1] for n in ext.nodes if n.kind != "file")


def test_macro_defined_functions_are_named_by_their_argument() -> None:
    src = (
        "SYSCALL_DEFINE(openat, int dfd) {\n  return do_open(dfd);\n}\n"
        "TEST_BEGIN(test_alloc) {\n  expect(1);\n}\n"
        "int plain(int x) {\n"
        "  for_each_possible_cpu(cpu) {\n    x++;\n  }\n"
        "  scoped_guard(mutex, &lock) {\n    x--;\n  }\n"
        "  return x;\n}\n"
    )
    names = _names("m.c", "c", src)
    assert "openat" in names
    assert "test_alloc" in names
    assert "plain" in names
    # loop/guard macros inside a function body are not functions, and macro names never are
    for junk in ("for_each_possible_cpu", "scoped_guard", "SYSCALL_DEFINE", "TEST_BEGIN", "cpu", "mutex"):
        assert junk not in names, junk


def test_cpp_namespace_block_is_not_a_function() -> None:
    names = _names("n.cpp", "cpp", "namespace app {\nint run(int a) { return a; }\n}\n")
    assert "run" in names or "app.run" in names
    assert "app" not in names


def _edges(root: Path, edge_type: str) -> set[tuple[str, str]]:
    with CognoiaDB(root, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT src_id, dst_id FROM code_edges WHERE edge_type = ?", (edge_type,)
        ).fetchall()
    out = set()
    for src, dst in rows:
        out.add((src.split(":", 1)[1], dst.split(":", 1)[1]))
    return out


def test_include_resolution_static_filter_and_nearest_candidate(tmp_path: Path) -> None:
    def w(rel: str, text: str) -> None:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    # two util.h headers: each .c must import the one beside it, not a random file of that name
    w("net/util.h", "int net_helper(int x);\n")
    w("net/util.c", '#include "util.h"\nint net_helper(int x) { return x; }\n')
    w("fs/util.h", "int fs_helper(int x);\n")
    w("fs/util.c", '#include "util.h"\nint fs_helper(int x) { return x; }\n')
    w("fs/inode.c", '#include "util.h"\nint inode_get(int x) { return fs_helper(x) + parse(x); }\n')
    # a static parse in another file must not be picked; the non-static one nearest wins
    w("net/proto.c", "static int parse(int x) { return x; }\n")
    w("fs/parse.c", "int parse(int x) { return x + 1; }\n")
    w("drivers/parse.c", "int parse(int x) { return x + 2; }\n")
    w("config.py", "x = 1\n")

    index_repository(tmp_path, full=True, enable_vec=False)

    imports = _edges(tmp_path, "IMPORTS")
    inode_imports = {dst for src, dst in imports if src.startswith("fs/inode.c")}
    assert any(d.startswith("fs/util.h") for d in inode_imports), inode_imports
    assert not any(d.startswith("net/") for d in inode_imports), inode_imports
    assert not any(d.endswith(".py") or ".py::" in d for d in inode_imports), inode_imports

    calls = _edges(tmp_path, "CALLS")
    from_inode = {dst for src, dst in calls if src == "fs/inode.c::inode_get"}
    # header -> sibling implementation makes fs/util.c reachable for fs_helper
    assert "fs/util.c::fs_helper" in from_inode, from_inode
    assert "net/proto.c::parse" not in from_inode, from_inode
    assert "fs/parse.c::parse" in from_inode, from_inode
    assert "drivers/parse.c::parse" not in from_inode, from_inode


def test_gtest_style_macro_is_named_after_suite_and_test() -> None:
    src = "TEST_F(DBTest, Empty) {\n  ASSERT_OK(Put(x));\n}\nTEST(Foo, Bar) { f(); }\nint MAX(int a) { return a; }\n"
    ex = extract_code_source(branch="b", rel_path="db_test.cc", language="cpp", source_text=src)
    names = [n.name for n in ex.nodes if n.kind != "file"]
    assert names == ["DBTest.Empty", "Foo.Bar", "MAX"]
    calls = {(e.src_id.rsplit("::", 1)[1], e.target_name) for e in ex.raw_edges if e.edge_type == "CALLS"}
    assert ("DBTest.Empty", "Put") in calls
