"""Folder map (ADR-055): one level of folders with the links between them, the detail of a box,
the fold of small boxes into "(outros)", the scoped graph and `needs_scope` for huge repos."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.ast_engine import folder_map
from cognoia.ast_engine.folder_map import OTHER, build_folder_index, folder_detail, folder_level
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_map_payload, build_viewer_payload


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


def test_root_level_lists_top_folders_and_links(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        idx = build_folder_index(db, branch)
    level = folder_level(idx)
    by_path = {c["path"]: c for c in level["children"]}
    assert {"core", "api", "cli"} <= set(by_path)
    assert by_path["core"]["type"] == "dir" and by_path["core"]["files"] == 2
    assert by_path["README.md"]["type"] == "file"
    links = {(lk["src"], lk["dst"]): lk["weight"] for lk in level["links"]}
    assert links.get(("api", "core"), 0) >= 3  # save, load, fmt (calls and imports)
    assert ("cli", "api") in links
    assert ("core", "api") not in links  # direction is kept
    assert level["parent"] is None


def test_inner_level_and_external_links(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        idx = build_folder_index(db, branch)
    level = folder_level(idx, "core/")
    by_path = {c["path"]: c for c in level["children"]}
    assert set(by_path) == {"core/store.py", "core/sub"}
    assert level["parent"] == ""
    assert by_path["core/store.py"]["ext_in"] >= 2  # used from api/, outside this level
    with pytest.raises(KeyError):
        folder_level(idx, "nope")


def test_small_boxes_fold_into_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    branch = _repo(tmp_path)
    monkeypatch.setattr(folder_map, "MAX_CHILDREN", 2)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        idx = build_folder_index(db, branch)
    level = folder_level(idx)
    assert len(level["children"]) == 2
    other = level["children"][-1]
    assert other["type"] == "other" and other["path"] == OTHER
    assert other["members"] >= 3
    assert level["symbols"] == idx.total_symbols  # nothing lost in the fold


def test_detail_reports_hubs_uses_and_used_by(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        idx = build_folder_index(db, branch)
        d = folder_detail(db, idx, "api")
    assert {u["path"] for u in d["uses"]} == {"core"}
    assert {u["path"] for u in d["used_by"]} == {"cli"}
    assert {h["name"] for h in d["hubs"]} >= {"post"}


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

    level = build_map_payload(tmp_path)
    assert level["total_symbols"] > 0 and level["graph_limit"] > 0
    assert build_map_payload(tmp_path, "api", detail=True)["path"] == "api"
