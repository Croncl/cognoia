"""ADR-089: memories follow code that moves, and memories about a file are found and flagged."""

from __future__ import annotations

from pathlib import Path

import pygit2

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import IndexSummary, index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_viewer_payload

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="light", use_vec=False)
PAY = "def pay(x):\n    total = x + 1\n    return total\n"
TAX = "def tax(x):\n    rate = x * 2\n    return rate\n"
CART = "class Cart:\n    def add(self, item):\n        self.items.append(item)\n        return self\n"


def _commit(root: Path) -> None:
    repo = pygit2.Repository(str(root))
    repo.index.add_all()
    repo.index.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, "c", repo.index.write_tree(), parents)


def _write(root: Path, **files: str | None) -> None:
    """`pkg__a="..."` writes pkg/a.py; None deletes it."""
    for key, text in files.items():
        p = root / (key.replace("__", "/") + ".py")
        if text is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")


def _repo(root: Path, **files: str) -> CognoiaToolService:
    pygit2.init_repository(str(root), initial_head="main")
    save_config(root, CFG)
    ensure_gitignore_entries(root)
    _write(root, **files)
    _index(root)
    return CognoiaToolService(root)


def _index(root: Path) -> IndexSummary:
    _commit(root)
    return index_repository(root, enable_vec=False, cfg=CFG)


def _remember(svc: CognoiaToolService, target: str, scope: str = "symbol") -> str:
    res = svc.remember(kind="gotcha", title=f"about {target}", body="note", targets=[target], scope=scope)
    assert not any("Anchors not found" in w for w in res.get("warnings", []))
    return res["memory_id"]


def _memory(root: Path, mem_id: str) -> tuple[str, list[str]]:
    with CognoiaDB(root, enable_vec=False) as db:
        m = db.get_memory(mem_id)
        assert m is not None
        return m.status, [link["target_id"] for link in m.links]


def test_renamed_file_keeps_its_memories_active(tmp_path: Path) -> None:
    svc = _repo(tmp_path, pkg__a=PAY + "\n\n" + TAX)
    sym, module = _remember(svc, "pkg/a.py::pay"), _remember(svc, "pkg/a.py", "module")
    (tmp_path / "pkg/a.py").rename(tmp_path / "pkg/b.py")
    summary = _index(tmp_path)
    assert (summary.memories_moved, summary.stale_triggered, summary.needs_review_triggered) == (2, 0, 0)
    assert _memory(tmp_path, sym) == ("active", ["main:pkg/b.py::pay"])
    assert _memory(tmp_path, module) == ("active", ["pkg/b.py"])


def test_symbol_edited_while_its_file_moved(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=f"{PAY}\n\n{TAX}\n\n{CART}")
    body, signature = _remember(svc, "a.py::pay"), _remember(svc, "a.py::tax")
    module = _remember(svc, "a.py", "module")
    more = "def one():\n    return 'one'\n\n\ndef two():\n    return 'two'\n"
    _write(tmp_path, a=f"{PAY}\n\n{TAX}\n\n{CART}\n\n{more}")
    _index(tmp_path)
    new = f"import os\n\n{PAY.replace('x + 1', 'x + 9')}\n\n{TAX.replace('(x)', '(x, y)')}\n\n{CART}\n\n{more}"
    _write(tmp_path, a=None, sub__b=new)
    _index(tmp_path)
    assert _memory(tmp_path, body) == ("needs_review", ["main:sub/b.py::pay"])
    assert _memory(tmp_path, signature) == ("stale", ["main:sub/b.py::tax"])
    assert _memory(tmp_path, module) == ("active", ["sub/b.py"])


def test_function_taken_to_another_module_and_method_to_another_class(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=f"{PAY}\n\n{TAX}", c=CART, d="x = 1\n")
    fn, method = _remember(svc, "a.py::pay"), _remember(svc, "c.py::Cart.add")
    _write(tmp_path, a=f"from d import pay\n\n\n{TAX}", c="y = 1\n", d=f"{PAY}\n\n{CART.replace('Cart', 'Basket')}")
    assert _index(tmp_path).memories_moved == 2
    assert _memory(tmp_path, fn) == ("active", ["main:d.py::pay"])
    assert _memory(tmp_path, method) == ("active", ["main:d.py::Basket.add"])


def test_deleted_code_goes_stale_even_with_a_lookalike_elsewhere(tmp_path: Path) -> None:
    # the same boilerplate method lives in another class: it is not where Cart.add went
    svc = _repo(tmp_path, a=CART, b=CART.replace("Cart", "Basket"), c=PAY)
    method, module = _remember(svc, "a.py::Cart.add"), _remember(svc, "c.py")
    _write(tmp_path, a=None, c=None)
    summary = _index(tmp_path)
    assert (summary.memories_moved, summary.stale_triggered) == (0, 2)
    assert _memory(tmp_path, method) == ("stale", ["main:a.py::Cart.add"])
    assert _memory(tmp_path, module) == ("stale", ["c.py"])


def test_two_possible_places_decide_nothing(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=PAY)
    mem = _remember(svc, "a.py::pay")
    _write(tmp_path, a=None, b=PAY, c=PAY)
    _index(tmp_path)
    assert _memory(tmp_path, mem) == ("stale", ["main:a.py::pay"])


def test_uncommitted_move_is_followed_by_the_next_query(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=f"{PAY}\n\n{TAX}", b="x = 1\n")
    mem = _remember(svc, "a.py::pay")
    _write(tmp_path, a=TAX, b=PAY)
    assert svc.inspect_context("pay")["memories"][0]["id"] == mem
    assert _memory(tmp_path, mem) == ("active", ["main:b.py::pay"])
    assert _index(tmp_path).stale_triggered == 0


def test_code_cut_in_one_refresh_and_pasted_in_a_later_one(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=f"{PAY}\n\n{TAX}", b="x = 1\n")
    mem = _remember(svc, "a.py::pay")
    _write(tmp_path, a=TAX)
    svc.inspect_context("tax")
    assert _memory(tmp_path, mem) == ("needs_review", ["main:a.py::pay"])
    _write(tmp_path, b=PAY)
    svc.inspect_context("pay")
    # the anchor is right again; the review already asked for stays with the person
    assert _memory(tmp_path, mem) == ("needs_review", ["main:b.py::pay"])


def test_syntax_error_does_not_send_the_memory_to_a_copy(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=PAY, copy=PAY)
    mem = _remember(svc, "a.py::pay")
    _write(tmp_path, a="x = (\n" + PAY)  # the parser loses `pay` until the parenthesis is closed
    svc.inspect_context("copy.py")
    assert _memory(tmp_path, mem) == ("needs_review", ["main:a.py::pay"])
    _write(tmp_path, a="x = ()\n\n\n" + PAY)
    svc.inspect_context("pay")
    assert _memory(tmp_path, mem) == ("needs_review", ["main:a.py::pay"])


def test_file_memories_show_up_when_the_file_is_inspected(tmp_path: Path) -> None:
    svc = _repo(tmp_path, pkg__a=PAY)
    module, path_only = _remember(svc, "pkg/a.py", "module"), _remember(svc, "pkg/a.py")
    svc.session_summary(goal="touched the file", files=["pkg/a.py"])
    for target in ("pkg/a.py", "pay"):
        assert {m["id"] for m in svc.inspect_context(target)["memories"]} == {module, path_only}
    edges = [e for e in build_viewer_payload(tmp_path)["memory_edges"] if e["src_id"] == module]
    assert [e["dst_id"] for e in edges] == ["main:pkg/a.py::<file>"]
    # editing the file does not flag a note about the whole file
    _write(tmp_path, pkg__a=PAY + "\n\n" + TAX)
    _index(tmp_path)
    assert _memory(tmp_path, path_only) == ("active", ["pkg/a.py"])


def test_file_deleted_on_another_branch_leaves_the_memory_alone(tmp_path: Path) -> None:
    svc = _repo(tmp_path, a=PAY, b=TAX)
    mem = _remember(svc, "a.py", "module")
    repo = pygit2.Repository(str(tmp_path))
    repo.branches.local.create("feature", repo[repo.head.target])
    repo.checkout("refs/heads/feature")
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    _write(tmp_path, a=None)
    _index(tmp_path)
    assert _memory(tmp_path, mem) == ("active", ["a.py"])
