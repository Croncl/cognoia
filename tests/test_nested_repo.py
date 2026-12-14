"""A git worktree or repository inside the project (`.claude/worktrees/<name>`) is not indexed."""

from __future__ import annotations

from pathlib import Path

import pygit2

from cognoia.ast_engine.detect import discover_files, in_nested_repo
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="light", use_vec=False)


def _paths(root: Path) -> set[str]:
    with CognoiaDB(root, config=CFG, enable_vec=False) as db:
        return set(db.get_files_map("main"))


def test_nested_checkout_is_skipped_and_purged(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    copy = tmp_path / ".claude" / "worktrees" / "old"
    copy.mkdir(parents=True)
    (copy / "app.py").write_text("def run():\n    return 0\n", encoding="utf-8")
    idx = repo.index
    idx.add("app.py")
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])

    # Before the folder is a checkout, its copy is indexed like any untracked file.
    index_repository(tmp_path, enable_vec=False)
    assert ".claude/worktrees/old/app.py" in _paths(tmp_path)

    # A worktree has a `.git` file; from now on the copy is skipped and the old rows go away
    # on the next incremental run, which no diff would otherwise trigger.
    (copy / ".git").write_text("gitdir: /elsewhere/.git/worktrees/old\n", encoding="utf-8")
    assert in_nested_repo(tmp_path, ".claude/worktrees/old/app.py")
    assert not in_nested_repo(tmp_path, "app.py")
    assert {f.rel_path for f in discover_files(tmp_path, CFG)} >= {"app.py"}
    assert not any(f.rel_path.startswith(".claude/") for f in discover_files(tmp_path, CFG))
    index_repository(tmp_path, enable_vec=False)
    assert _paths(tmp_path) >= {"app.py"}
    assert not any(p.startswith(".claude/worktrees/") for p in _paths(tmp_path))
