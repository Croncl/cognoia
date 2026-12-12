"""Symbols and calls across languages (ADR-043): each sample must yield its definitions
and the calls between them, and a guess by bare name must never cross language families."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.ast_engine.extract import extract_code_source, load_parser
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB

SAMPLES: dict[str, tuple[str, str, set[str]]] = {
    # file: (language, source, expected symbols)
    "P.cs": (
        "c_sharp",
        ("namespace App { public interface IRepo { int Find(int id); }\n"
        "public class P { IRepo repo; public int Load(int id){ return Parse(id) + repo.Find(id); }\n"
        "static int Parse(int i){ return i; } } }\n"),
        {"IRepo", "IRepo.Find", "P", "P.Load", "P.Parse"},
    ),
    "c.c": (
        "c",
        ("struct node { struct node *next; };\nstatic int parse(int i){ return i; }\n"
        "int load(struct node *n, int id){ return parse(id); }\n"),
        {"node", "parse", "load"},
    ),
    "x.cpp": (
        "cpp",
        ("class Repo { public: int find(int id) { return norm(id); } int norm(int i); };\n"
        "int Repo::norm(int i) { return i; }\n"),
        {"Repo", "Repo.find", "norm"},
    ),
    "k.kt": (
        "kotlin",
        "class K { fun load(id: Int): Int { return repo.parse(id) + top(id) } }\nfun top(i: Int): Int = i\n",
        {"K", "K.load", "top"},
    ),
    "r.rb": ("ruby", "class R\n  def load(id)\n    check(id)\n  end\n  def check(i) = i\nend\n", {"R", "R.load", "R.check"}),
    "p.php": (
        "php",
        "<?php\nclass P { function load($id){ return $this->parse($id); } function parse($i){ return $i; } }\n",
        {"P", "P.load", "P.parse"},
    ),
    "s.scala": (
        "scala",
        "class S { def load(id: Int): Int = O.parse(id) }\nobject O { def parse(i: Int): Int = i }\n",
        {"S", "S.load", "O", "O.parse"},
    ),
    "w.swift": (
        "swift",
        "class W { func load(id: Int) -> Int { return conv(id) } }\nfunc conv(_ i: Int) -> Int { return i }\n",
        {"W", "W.load", "conv"},
    ),
    "lib.rs": (
        "rust",
        ("pub struct Store;\npub trait Load { fn load(&self) -> u32; }\n"
        "impl Store { pub fn new() -> Self { Store } pub fn get(&self) -> u32 { decode(1) } }\n"
        "impl Load for Store { fn load(&self) -> u32 { self.get() } }\n"
        "fn decode(k: u32) -> u32 { k }\npub fn entry() -> u32 { Store::new().get() }\n"),
        {"Store", "Load", "Store.new", "Store.get", "Store.load", "decode", "entry"},
    ),
    "m.go": (
        "go",
        ("package main\ntype Repo struct{}\nfunc (r *Repo) Load(id int) int { return parse(id) }\n"
        "func parse(i int) int { return i }\n"),
        {"Repo", "Repo.Load", "parse"},
    ),
    "l.lua": ("lua", "local M = {}\nfunction M.load(id) return M.fetch(id) end\nfunction M.fetch(i) return i end\n", {"load", "fetch"}),
    "t.sh": ("bash", "build() { compile_all; }\ncompile_all() { echo ok; }\n", {"build", "compile_all"}),
}

EXPECTED_CALLS = {
    ("P.cs", "P.Load", "P.Parse"),
    ("c.c", "load", "parse"),
    ("x.cpp", "Repo.find", "norm"),
    ("k.kt", "K.load", "top"),
    ("r.rb", "R.load", "R.check"),
    ("p.php", "P.load", "P.parse"),
    ("s.scala", "S.load", "O.parse"),
    ("w.swift", "W.load", "conv"),
    ("lib.rs", "Store.get", "decode"),
    ("lib.rs", "Store.load", "Store.get"),
    ("lib.rs", "entry", "Store.new"),
    ("m.go", "Repo.Load", "parse"),
    ("l.lua", "load", "fetch"),
    ("t.sh", "build", "compile_all"),
}


@pytest.mark.parametrize("rel", sorted(SAMPLES))
def test_symbols_per_language(rel: str) -> None:
    language, source, expected = SAMPLES[rel]
    load_parser(language)  # the grammar itself must load offline
    ext = extract_code_source(branch="b", rel_path=rel, language=language, source_text=source)
    names = {n.id.split("::", 1)[1] for n in ext.nodes if n.kind != "file"}
    assert names == expected


def test_calls_resolve_within_each_language(tmp_path: Path) -> None:
    for rel, (_, source, _) in SAMPLES.items():
        (tmp_path / rel).write_text(source, encoding="utf-8")
    # a Ruby bare call with no Ruby definition must not reach C/Go/Lua functions of that name
    (tmp_path / "q.rb").write_text("class Q\n  def run\n    parse(1)\n  end\nend\n", encoding="utf-8")
    branch = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT src_id, dst_id FROM code_edges WHERE edge_type = 'CALLS'"
        ).fetchall()
    calls = set()
    for src, dst in rows:
        sfile, sname = src.removeprefix(f"{branch}:").split("::", 1)
        dfile, dname = dst.removeprefix(f"{branch}:").split("::", 1)
        calls.add((sfile, sname, dfile, dname))
    for rel, src, dst in EXPECTED_CALLS:
        assert (rel, src, rel, dst) in calls, (rel, src, dst)
    assert not [c for c in calls if c[0] == "q.rb"], "bare-name guess crossed languages"
    assert all(Path(s).suffix == Path(d).suffix for s, _, d, _ in calls)
