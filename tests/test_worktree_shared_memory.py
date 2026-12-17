"""Linked git worktrees share the main checkout's memory.db and trust list (ADR-072)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.cli import app
from cognoia.config import (
    CognoiaConfig,
    cognoia_dir,
    load_config,
    main_worktree_root,
    memory_db_path,
    save_config,
    shared_data_dir,
    structure_db_path,
)
from cognoia.memory_engine.safety import load_trust
from cognoia.storage.db import CognoiaDB

runner = CliRunner()
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs the git CLI for `worktree add`")


def _main_repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text("def charge_invoice(amount):\n    return amount\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(root)]).exit_code == 0


def _add_worktree(main: Path, path: Path, branch: str) -> None:
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", "-b", branch, str(path)],
        check=True,
        capture_output=True,
    )


def test_worktree_detection(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _main_repo(main)
    inside = main / ".claude" / "worktrees" / "t1"
    outside = tmp_path / "t2"
    _add_worktree(main, inside, "task/t1")
    _add_worktree(main, outside, "task/t2")

    assert main_worktree_root(main) is None
    assert main_worktree_root(inside) == main.resolve()
    assert main_worktree_root(outside) == main.resolve()
    assert main_worktree_root(tmp_path) is None  # not a repository


def test_memory_saved_in_one_worktree_reaches_the_others(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _main_repo(main)
    wt = tmp_path / "task-1"
    _add_worktree(main, wt, "task/1")
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(wt)]).exit_code == 0

    # Graph stays per worktree; memories and trust are the main checkout's.
    assert structure_db_path(wt) == cognoia_dir(wt) / "structure.db"
    assert memory_db_path(wt) == cognoia_dir(main.resolve()) / "memory.db"
    assert shared_data_dir(wt) == cognoia_dir(main.resolve())

    mid = CognoiaToolService(wt).remember(
        kind="decision", title="Invoices round half up", what="w", why="y", where="billing.py", learned="l"
    )["memory_id"]

    with CognoiaDB(main, config=load_config(main), enable_vec=False) as db:
        assert db.get_memory(mid) is not None
        assert load_trust(db).is_trusted(db.get_memory(mid))  # created on this machine, in any worktree
    hits = CognoiaToolService(main).query_brain("Invoices round half up", scope="memory")
    assert mid in str(hits)
    assert not (cognoia_dir(wt) / "trust.json").exists()


def test_opt_out_and_uninitialized_main_keep_local_storage(tmp_path: Path) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _main_repo(main)
    wt = tmp_path / "task-2"
    _add_worktree(main, wt, "task/2")
    save_config(wt, CognoiaConfig(mode="light", use_vec=False, worktree_shared_memory=False))
    assert memory_db_path(wt) == cognoia_dir(wt) / "memory.db"

    plain = tmp_path / "plain"
    plain.mkdir()
    repo = pygit2.init_repository(str(plain), initial_head="main")
    (plain / "a.py").write_text("x = 1\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    wt2 = tmp_path / "plain-wt"
    _add_worktree(plain, wt2, "task/3")
    assert memory_db_path(wt2) == cognoia_dir(wt2) / "memory.db"  # main never ran `cognoia init`
