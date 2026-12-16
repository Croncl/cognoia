"""Scoped graph (`/api/graph?path=`) and `needs_scope` for repositories too big to draw whole;
with the folder map gone (ADR-065) the architecture tab is how such a repository is explored."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.architecture import build_architecture, edge_links
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_viewer_payload


def _repo(root: Path) -> str:
    files = {
        "core/store.py": "def save(x):\n    return x\n\ndef load(x):\n    return x\n",
        "core/sub/fmt.py": "def fmt(x):\n    return str(x)\n",
        "api/routes.py": (
            "from core.store import save, load\nfrom core.sub.fmt import fmt\n\n"
            "def post(x):\n    return fmt(save(x))\n\ndef get(x):\n    return load(x)\n"
        ),
        "cli/main.py": "from api.routes import post\n\ndef run():\n    return post(1)\n",
        "README.md": "# Demo\n\nSome text.\n",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return index_repository(root, full=True, enable_vec=False).branch


def test_viewer_payloads_scope_and_needs_scope(tmp_path: Path) -> None:
    _repo(tmp_path)
    full = build_viewer_payload(tmp_path)
    assert full["nodes"] and "needs_scope" not in full

    huge = build_viewer_payload(tmp_path, scope_symbols=2)
    assert huge["nodes"] == [] and huge["needs_scope"]["limit"] == 2

    scoped = build_viewer_payload(tmp_path, path="core", scope_symbols=2)
    assert scoped["scope"] == "core"
    files = {n["file_path"] for n in scoped["nodes"]}
    assert files and all(f.startswith("core/") for f in files)
    ids = {n["id"] for n in scoped["nodes"]}
    assert all(e["src_id"] in ids and e["dst_id"] in ids for e in scoped["edges"])


def test_architecture_scope_counts_outside_links(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        whole = build_architecture(db, branch, tmp_path, max_modules=3)
        core = build_architecture(db, branch, tmp_path, scope="core/")
        deep = build_architecture(db, branch, tmp_path, scope="core", max_modules=1)
        sub = build_architecture(db, branch, tmp_path, scope="core/sub", max_modules=1)
    assert whole["level"] == "folder" and whole["scope"] == ""
    assert {m["id"] for m in whole["modules"]} >= {"core", "api", "cli"}

    assert core["scope"] == "core" and core["level"] == "file"
    mods = {m["id"]: m for m in core["modules"]}
    assert set(mods) == {"core/store.py", "core/sub/fmt.py"}
    assert mods["core/store.py"]["ext_in"] >= 2  # save and load, called from api/
    assert mods["core/sub/fmt.py"]["ext_in"] >= 1
    assert core["totals"]["ext_out"] == 0 and core["totals"]["ext_in"] >= 3

    # too many files for the box limit: subfolders become boxes, loose files stay files
    kinds = {m["id"]: m["kind"] for m in deep["modules"]}
    assert kinds == {"core/store.py": "file", "core/sub": "folder"}
    # only loose files in the open folder: they stay files even over the limit
    assert sub["level"] == "file" and [m["kind"] for m in sub["modules"]] == ["file"]


def test_edge_links_lists_symbol_links_behind_an_arrow(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        files = edge_links(db, branch, ["api/routes.py"], ["core/store.py"])
        folders = edge_links(db, branch, ["api"], ["core"], max_modules=3)
        none = edge_links(db, branch, ["core/store.py"], ["api/routes.py"])
        again = edge_links(db, branch, ["api/routes.py"], ["core/store.py"])
    pairs = {(lk["src_name"], lk["dst_name"]) for lk in files["links"] if lk["edge_type"] == "CALLS"}
    assert {("post", "save"), ("get", "load")} <= pairs
    assert all(lk["src_path"] == "api/routes.py" and lk["dst_path"] == "core/store.py" for lk in files["links"])
    assert ("post", "fmt") in {(lk["src_name"], lk["dst_name"]) for lk in folders["links"]}
    assert none["total"] == 0  # direction is kept
    assert again["total"] == files["total"]  # temp tables are emptied between calls
