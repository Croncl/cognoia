"""Generated eval questions (ADR-064): sampling, leak filter, file format. The LLM is faked."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cognoia.ast_engine.indexer import index_repository
from cognoia.memory_engine.eval_gen import (
    Target,
    code_targets,
    generate_cases,
    leaks,
    memory_targets,
    write_cases,
)
from cognoia.memory_engine.evaluation import load_cases
from cognoia.storage.db import CognoiaDB

FILES = {
    "core/store.py": (
        "def save_item(item, store):\n"
        "    key = item.key\n"
        "    store[key] = item\n"
        "    return key\n\n\n"
        "def tiny(x):\n    return x\n"
    ),
    "core/billing.py": (
        "class InvoiceBuilder:\n"
        "    def total(self, lines):\n"
        "        amount = 0\n"
        "        for line in lines:\n"
        "            amount += line.price\n"
        "        return amount\n"
    ),
    "tests/test_store.py": (
        "def test_save_item():\n"
        "    store = {}\n"
        "    assert store == {}\n"
        "    assert True\n"
    ),
}


def _project(root: Path) -> str:
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return index_repository(root, full=True, enable_vec=False).branch


def test_code_targets_skip_tests_and_one_liners_and_are_seeded(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        a = [t.expect for t in code_targets(db, tmp_path, branch, seed=0)]
        b = [t.expect for t in code_targets(db, tmp_path, branch, seed=0)]
        snippet = next(t.text for t in code_targets(db, tmp_path, branch) if t.expect == "store.py::save_item")
    assert a == b
    assert "store.py::save_item" in a
    assert any(e.startswith("billing.py::InvoiceBuilder") for e in a)
    assert not any(e.startswith("test_store.py") for e in a)
    assert "store.py::tiny" not in a  # under _MIN_LINES
    assert "store[key] = item" in snippet


def test_leak_filter() -> None:
    t = Target(expect="store.py::save_item", scope="code", text="def save_item(item, storeMap):\n  pass", name="save_item", stem="store")
    assert leaks("onde fica save_item?", t)
    assert leaks("como o storeMap é preenchido?", t)
    assert leaks("o que faz o store?", t)  # the file stem names the answer too
    assert not leaks("como guardar um item pela chave?", t)
    m = Target(expect="Usar WAL", scope="memory", text="Usar WAL\n\nporque...", name="Usar WAL")
    assert leaks("por que usar wal no banco?", m)
    assert not leaks("por que o banco grava em log antes?", m)
    m2 = Target(expect="Tour", scope="memory", text="Tour\n\nbuild_tour filtra hubs", name="Tour")
    assert leaks("por que build_tour filtra?", m2)


def test_generate_skips_leaks_and_known_targets_and_bounds_calls(tmp_path: Path) -> None:
    targets = [
        Target(expect="a.py::f", scope="code", text="def f(): ...", name="f"),
        Target(expect="b.py::g", scope="code", text="def g_value(): ...", name="g"),
        Target(expect="c.py::h", scope="code", text="def h(): ...", name="h"),
    ]
    answers = iter(["qual é a g_value usada?", "como somar os preços de uma fatura?"])
    calls: list[str] = []

    def ask(prompt: str) -> str:
        calls.append(prompt)
        return next(answers)

    cases = generate_cases(iter(targets), 5, ask=ask, skip={"A.PY::F"})
    assert [c.expect for c in cases] == [["c.py::h"]]  # a skipped as known, b leaked
    assert len(calls) == 2 and "def g_value" in calls[0]

    looping = generate_cases(iter(targets * 10), 1, ask=lambda p: "f", max_tries=4)
    assert looping == []  # too short each time, stops after max_tries

    with pytest.raises(ValueError):
        generate_cases(iter(targets), 1, ask=ask, lang="xx")


def test_memory_targets_and_written_file_loads(tmp_path: Path) -> None:
    _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.create_memory(kind="decision", title="Faturas em centavos", body="Evita erro de arredondamento.", branch="main", scope="global")
        db.create_memory(kind="decision", title="Antiga", body="x", branch="main", scope="global", status="stale")
        db.create_memory(kind="session_summary", title="Handoff", body="y", branch="main", scope="global")
        mems = list(memory_targets(db))
    assert [m.expect for m in mems] == ["Faturas em centavos"]

    out = tmp_path / "gen.jsonl"
    cases = generate_cases(iter(mems), 1, ask=lambda p: "por que guardar valores sem casas decimais?")
    write_cases(out, cases, source="llm:fake", append=False, header="test")
    write_cases(out, cases, source="llm:fake", append=True, header="ignored")
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "// test" and len(lines) == 3
    assert json.loads(lines[1])["source"] == "llm:fake"
    loaded = load_cases(out)
    assert loaded[0].scope == "memory" and loaded[0].expect == ["Faturas em centavos"]
