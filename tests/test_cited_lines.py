"""ADR-095: an anchor that cites lines asks for review only when those lines change.
ADR-094: a new version given by `supersedes_id` keeps the topic."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_anchor_moves import _index, _memory, _repo, _write
from typer.testing import CliRunner

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import export_memories, import_memories

SRC = (
    "LIMIT = 3\n"
    "\n"
    "def pay(x):\n"
    "    base = x + 1\n"
    "    fee = base * LIMIT\n"
    "    print(fee)\n"
    "    print(fee)\n"
    "    return fee\n"
)


def _cite(svc: CognoiaToolService, *targets: str) -> dict:
    return svc.remember(kind="gotcha", title=f"about {targets}", body="note", targets=list(targets))


def _edit(root: Path, svc: CognoiaToolService, old: str, new: str, commit: bool) -> None:
    text = (root / "a.py").read_text(encoding="utf-8")
    assert old in text
    _write(root, a=text.replace(old, new))
    if commit:
        _index(root)
    else:
        svc.query_brain("pay")


@pytest.mark.parametrize("commit", [True, False])
def test_only_a_change_in_the_cited_lines_asks_for_review(tmp_path: Path, commit: bool) -> None:
    svc = _repo(tmp_path, a=SRC)
    res = _cite(svc, "a.py:5")
    assert res["cited_in"] == ["a.py::pay"] and "Anchors not found" not in str(res)
    cited, whole = res["memory_id"], _cite(svc, "a.py::pay")["memory_id"]

    _edit(tmp_path, svc, "    base = x + 1\n", "    base = x + 2\n    # shifted\n\n", commit)
    assert _memory(tmp_path, cited) == ("active", ["main:a.py::pay"])
    assert _memory(tmp_path, whole)[0] == "needs_review"

    _edit(tmp_path, svc, "base * LIMIT", "base * 9", commit)
    assert _memory(tmp_path, cited)[0] == "needs_review"


def test_signature_change_still_marks_stale(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)
    cited = _cite(svc, "a.py:5")["memory_id"]
    _edit(tmp_path, svc, "def pay(x)", "def pay(x, y)", True)
    assert _memory(tmp_path, cited)[0] == "stale"


def test_line_outside_symbols_belongs_to_the_file(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)
    cited = _cite(svc, "a.py:1")["memory_id"]
    _edit(tmp_path, svc, "x + 1", "x + 2", True)
    assert _memory(tmp_path, cited) == ("active", ["main:a.py::<file>"])
    _edit(tmp_path, svc, "LIMIT = 3", "LIMIT = 4", True)
    assert _memory(tmp_path, cited)[0] == "needs_review"


def test_what_cannot_be_checked_falls_back_to_the_whole_symbol(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)
    repeated = _cite(svc, "a.py:6")  # the same line twice: one could change unseen
    mixed = _cite(svc, "a.py:5", "a.py::pay")
    assert "cited_in" not in repeated and "cited_in" not in mixed
    _edit(tmp_path, svc, "x + 1", "x + 2", True)
    assert _memory(tmp_path, repeated["memory_id"]) == ("needs_review", ["main:a.py::pay"])
    assert _memory(tmp_path, mixed["memory_id"]) == ("needs_review", ["main:a.py::pay"])
    assert "Anchors not found" in str(_cite(svc, "a.py:999"))


def test_two_citations_in_one_symbol_must_both_hold(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)
    both = _cite(svc, "a.py:4", "a.py:7-8")["memory_id"]
    _edit(tmp_path, svc, "base * LIMIT", "base * 9", True)
    assert _memory(tmp_path, both)[0] == "active"
    _edit(tmp_path, svc, "return fee", "return -fee", True)
    assert _memory(tmp_path, both)[0] == "needs_review"


def test_citation_follows_a_renamed_file(tmp_path: Path) -> None:
    more = SRC + "\ndef a1():\n    return 1\n\ndef a2():\n    return 2\n"
    svc = _repo(tmp_path, a=more)
    cited = _cite(svc, "a.py:5")["memory_id"]
    _write(tmp_path, a=None, b=more.replace("x + 1", "x + 2"))
    _index(tmp_path)
    assert _memory(tmp_path, cited) == ("active", ["main:b.py::pay"])
    _write(tmp_path, b=more.replace("base * LIMIT", "base * 9"))
    _index(tmp_path)
    assert _memory(tmp_path, cited)[0] == "needs_review"


def test_cli_cites_uncommitted_lines_and_export_keeps_them(tmp_path: Path) -> None:
    root, other = tmp_path / "r", tmp_path / "o"
    root.mkdir()
    other.mkdir()
    _repo(root, a=SRC)
    _write(root, a="import os\n" + SRC)
    args = ["remember", "-t", "fee", "-b", "note", "--target", "a.py:6", "--path", str(root)]
    assert CliRunner().invoke(app, args).exit_code == 0
    with CognoiaDB(root, enable_vec=False) as db:
        [mem] = db.list_memories()
        assert mem.links[0]["target_id"] == "main:a.py::pay" and mem.links[0]["cite"].startswith("1:")
        export_memories(db, tmp_path / "m.jsonl")
    with CognoiaDB(other, enable_vec=False) as db:
        import_memories(db, tmp_path / "m.jsonl")
        assert db.list_memories()[0].links == mem.links


def test_old_memory_db_gains_the_cite_column(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)
    old = _cite(svc, "a.py::pay")["memory_id"]
    con = sqlite3.connect(tmp_path / ".cognoia" / "memory.db")
    con.execute("ALTER TABLE memory_links DROP COLUMN cite")
    con.commit()
    con.close()
    assert _memory(tmp_path, old) == ("active", ["main:a.py::pay"])
    assert _cite(svc, "a.py:5")["cited_in"] == ["a.py::pay"]


def test_new_version_by_id_keeps_the_topic(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=SRC)

    def save(title: str, **kw: str) -> dict:
        return svc.remember(kind="decision", title=title, body=title, **kw)

    v1 = save("one", topic_key="area/x")
    v2 = save("two", supersedes_id=v1["memory_id"])
    assert v2["topic_key"] == "area/x" and v2["version"] == 2
    assert save("three", topic_key="area/x")["superseded"] == v2["memory_id"]
    # an explicit topic wins, and an old version does not give the topic a second live one
    assert save("moved", supersedes_id=v2["memory_id"], topic_key="area/y")["topic_key"] == "area/y"
    assert save("late", supersedes_id=v1["memory_id"])["topic_key"] is None
