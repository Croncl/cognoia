"""Tests for incremental Git diff indexing via pygit2."""

from __future__ import annotations

from pathlib import Path

import pygit2

from syngraph.ast_engine.indexer import index_repository
from syngraph.storage.db import SynGraphDB


def _init_git_repo(repo_dir: Path) -> pygit2.Repository:
    repo = pygit2.init_repository(str(repo_dir), initial_head="main")
    cfg = repo.config
    cfg["user.name"] = "Test User"
    cfg["user.email"] = "test@example.com"
    return repo


def _commit_all(repo: pygit2.Repository, message: str) -> str:
    idx = repo.index
    idx.add_all()
    idx.write()
    tree = idx.write_tree()
    sig = pygit2.Signature("Test User", "test@example.com")
    parents = [] if repo.head_is_unborn else [repo.head.target]
    oid = repo.create_commit("HEAD", sig, sig, message, tree, parents)
    return str(oid)


def test_incremental_commit_diff_and_deletion(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import alpha\n\ndef beta():\n    return alpha()\n", encoding="utf-8")
    c1 = _commit_all(repo, "initial commit")

    s1 = index_repository(tmp_path, full=True, enable_vec=False)
    assert s1.branch == "main"
    assert s1.commit_sha == c1
    assert s1.files_indexed == 2

    # Modify only b.py and add c.py; a.py must be skipped
    (tmp_path / "b.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("def gamma():\n    return 3\n", encoding="utf-8")
    c2 = _commit_all(repo, "update b and add c")

    s2 = index_repository(tmp_path, full=False, enable_vec=False)
    assert s2.commit_sha == c2
    assert s2.files_indexed == 2
    assert s2.files_deleted == 0

    # Delete c.py in next commit
    (tmp_path / "c.py").unlink()
    _commit_all(repo, "remove c")

    s3 = index_repository(tmp_path, full=False, enable_vec=False)
    assert s3.files_deleted == 1
    assert s3.files_indexed == 0

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        assert db.find_nodes_by_name("gamma", branch="main") == []
        assert len(db.find_nodes_by_name("alpha", branch="main")) == 1
