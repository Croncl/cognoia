"""Edges from unchanged files follow a symbol that moved or a file that left the index."""

from __future__ import annotations

from pathlib import Path

import pygit2

from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="light", use_vec=False)


def _commit(repo: pygit2.Repository, msg: str) -> None:
    idx = repo.index
    idx.add_all()
    idx.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, msg, idx.write_tree(), parents)


def _calls_from(root: Path, src: str) -> set[str]:
    with CognoiaDB(root, config=CFG, enable_vec=False) as db:
        rows = db.struct_conn.execute(
            "SELECT dst_id FROM code_edges WHERE src_id = ? AND edge_type = 'CALLS'", (src,)
        )
        return {r[0] for r in rows}


def test_unchanged_caller_follows_moved_symbol(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "old.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "use.py").write_text("def main():\n    return helper()\n", encoding="utf-8")
    _commit(repo, "base")
    index_repository(tmp_path, enable_vec=False)
    assert _calls_from(tmp_path, "main:use.py::main") == {"main:old.py::helper"}

    # helper moves to a new file; use.py is not touched, so no diff names it
    (tmp_path / "old.py").unlink()
    (tmp_path / "new.py").write_text("def helper():\n    return 2\n", encoding="utf-8")
    _commit(repo, "move helper")
    index_repository(tmp_path, enable_vec=False)
    assert _calls_from(tmp_path, "main:use.py::main") == {"main:new.py::helper"}
