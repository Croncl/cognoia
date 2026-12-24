"""Calls on typed receivers reach the method of the class, or the one it inherits (ADR-090)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import EDGE_RULES_VERSION, index_repository
from cognoia.ast_engine.py_types import annotation_class
from cognoia.storage.db import CognoiaDB

MIXIN = "class Reads:\n    def fetch(self, k):\n        return k\n\n    @property\n    def size(self) -> int:\n        return 1\n"
STORE = (
    "from contextlib import contextmanager\nfrom typing import Iterator, Self\n\nfrom reads import Reads\n\n\n"
    "class Store(Reads):\n"
    "    def __enter__(self) -> Self:\n        return self\n\n"
    "    def clone(self) -> 'Store':\n        return self\n\n\n"
    "def open_store() -> Store:\n    return Store()\n\n\n"
    "@contextmanager\ndef session() -> Iterator[Store]:\n    yield Store()\n"
)
OTHER = "class Cache:\n    def fetch(self, k):\n        return None\n"


def _graph(root: Path, files: dict[str, str]) -> set[tuple[str, str, str]]:
    for rel, text in files.items():
        (root / rel).write_text(text, encoding="utf-8")
    branch = index_repository(root, full=True, enable_vec=False).branch
    with CognoiaDB(root, enable_vec=False) as db:
        return {
            (e["src_id"].split("::")[1], e["dst_id"].removeprefix(f"{branch}:"), e["confidence"])
            for e in db.get_all_edges(branch) if e["edge_type"] == "CALLS"
        }


@pytest.mark.parametrize(
    "body",
    [
        "def use(s: Store):\n    s.fetch(1)\n",
        "def use(s: 'Store | None' = None):\n    s.fetch(1)\n",
        "def use():\n    s = Store()\n    s.fetch(1)\n",
        "def use():\n    s = open_store()\n    s.fetch(1)\n",
        "def use():\n    with Store() as s:\n        s.fetch(1)\n",
        "def use():\n    with session() as s:\n        s.fetch(1)\n",
        "def use(s: Store):\n    s.clone().fetch(1)\n",
        "def use(s: Store):\n    def inner():\n        return s.fetch(1)\n    return inner\n",
        "async def use(s: Store):\n    await s.fetch(1)\n",
    ],
)
def test_an_inherited_method_is_found_through_the_receivers_type(tmp_path: Path, body: str) -> None:
    app = f"from cache import Cache\nfrom store import Store, open_store, session\n\n\n{body}"
    calls = _graph(tmp_path, {"reads.py": MIXIN, "store.py": STORE, "cache.py": OTHER, "app.py": app})
    assert ("use", "reads.py::Reads.fetch", "EXTRACTED") in calls
    assert not any(src == "use" and dst == "cache.py::Cache.fetch" for src, dst, _ in calls)


def test_attributes_of_self_and_properties_are_followed(tmp_path: Path) -> None:
    app = (
        "from store import Store\n\n\n"
        "class App:\n"
        "    def __init__(self, store: Store):\n        self.store = store\n        self.plain = 1\n\n"
        "    def fetch(self, k):\n        return self.store.fetch(k)\n\n"  # same name, another symbol
        "    def total(self):\n        return self.store.size + self.plain\n"
    )
    calls = _graph(tmp_path, {"reads.py": MIXIN, "store.py": STORE, "app.py": app})
    assert ("App.fetch", "reads.py::Reads.fetch", "EXTRACTED") in calls
    assert ("App.total", "reads.py::Reads.size", "EXTRACTED") in calls


def test_two_types_for_one_name_are_no_type(tmp_path: Path) -> None:
    app = (
        "from store import Store\nfrom cache import Cache\n\n\n"
        "def use(flag, items):\n    s = Store()\n    if flag:\n        s = Cache()\n    s.fetch(1)\n\n\n"
        "def loop(s: Store, items):\n    for s in items:\n        s.fetch(1)\n"
    )
    calls = _graph(tmp_path, {"reads.py": MIXIN, "store.py": STORE, "cache.py": OTHER, "app.py": app})
    assert not any(src in ("use", "loop") and "fetch" in dst and conf == "EXTRACTED" for src, dst, conf in calls)


def test_self_reaches_its_own_class_its_bases_and_overrides_only(tmp_path: Path) -> None:
    src = (
        "class Base:\n    def run(self):\n        return self.step()\n\n    def step(self):\n        return 0\n\n\n"
        "class Child(Base):\n    def step(self):\n        return super().step()\n\n\n"
        "class Stranger:\n    def step(self):\n        return 2\n"
    )
    calls = _graph(tmp_path, {"m.py": src})
    assert ("Base.run", "m.py::Base.step", "EXTRACTED") in calls
    assert ("Base.run", "m.py::Child.step", "INFERRED") in calls  # may land there
    assert ("Child.step", "m.py::Base.step", "EXTRACTED") in calls
    assert not any(dst == "m.py::Stranger.step" for _, dst, _ in calls)


def test_a_protocol_keeps_its_implementations(tmp_path: Path) -> None:
    src = (
        "from typing import Protocol\n\n\nclass Encoder(Protocol):\n    def encode(self): ...\n\n\n"
        "class Real:\n    def encode(self):\n        return 1\n\n\ndef use(e: Encoder):\n    e.encode()\n"
    )
    calls = _graph(tmp_path, {"m.py": src})
    assert ("use", "m.py::Encoder.encode", "EXTRACTED") in calls
    assert ("use", "m.py::Real.encode", "INFERRED") in calls


def test_a_class_from_outside_is_not_mistaken_for_ours(tmp_path: Path) -> None:
    """`Node` imported from a library is not the `Node` some other file of the project defines."""
    calls = _graph(tmp_path, {
        "ours.py": "class Node:\n    def walk(self):\n        return 1\n",
        "app.py": "from tree_lib import Node\n\n\ndef use(n: Node):\n    n.walk()\n",
    })
    assert not calls


def test_inspect_tells_nobody_calls_it_from_could_not_tell(tmp_path: Path) -> None:
    _graph(tmp_path, {
        "reads.py": MIXIN,
        "app.py": "from pathlib import Path\n\n\ndef guess(x):\n    x.fetch(1)\n\n\ndef lib(p: Path):\n    p.fetch(1)\n",
    })
    service = CognoiaToolService(tmp_path)
    seen = service.inspect_context("reads.py::Reads.fetch")
    assert "neighbors" not in seen or not any("<-CALLS" in n for ns in seen["neighbors"].values() for n in ns)
    assert seen["unlinked_calls"].startswith("1 functions call .fetch()") and "app.py" in seen["unlinked_calls"]
    (tmp_path / "app.py").write_text("def guess(x):\n    return x\n", encoding="utf-8")
    index_repository(tmp_path, full=True, enable_vec=False)
    assert "unlinked_calls" not in service.inspect_context("reads.py::Reads.fetch")


def test_new_link_rules_reach_an_existing_index_without_rebuilding_it(tmp_path: Path) -> None:
    files = {"reads.py": MIXIN, "store.py": STORE, "app.py": "from store import Store\n\n\ndef use(s: Store):\n    s.fetch(1)\n"}
    _graph(tmp_path, files)
    with CognoiaDB(tmp_path, enable_vec=False) as db:  # as an index from before ADR-090 left it
        branch = db.list_indexed_branches()[0]
        db.struct_conn.execute("DELETE FROM code_edges WHERE edge_type = 'CALLS'")
        db.upsert_edges([])
        db.delete_meta(f"edge_rules:{branch}")
        db.commit_structure()
    summary = index_repository(tmp_path, enable_vec=False)
    assert summary.files_indexed == 0
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        dsts = {e["dst_id"] for e in db.get_all_edges(branch) if e["edge_type"] == "CALLS"}
        assert db.get_meta(f"edge_rules:{branch}") == EDGE_RULES_VERSION
    assert f"{branch}:reads.py::Reads.fetch" in dsts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CognoiaDB", "CognoiaDB"), ("db.CognoiaDB | None", "CognoiaDB"), ("'Store'", "Store"),
        ("Optional[Store]", "Store"), ("Annotated[Store, Depends(x)]", "Store"),
        ("list[Store]", None), ("Store | Cache", None), ("None", None), ("", None),
    ],
)
def test_annotation_class(text: str, expected: str | None) -> None:
    assert annotation_class(text) == expected
