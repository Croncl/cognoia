"""Re-running `init` keeps config and memories; git hooks never run two indexers at once."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.config import load_config
from cognoia.git_bridge.hooks import install_git_hooks

runner = CliRunner()


def _make_repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])


def test_init_twice_keeps_config_and_memories(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    p = ["--path", str(tmp_path)]
    assert runner.invoke(app, ["init", "--no-vec", *p]).exit_code == 0

    cfg_file = tmp_path / ".cognoia" / "config.toml"
    cfg_file.write_text(
        cfg_file.read_text(encoding="utf-8").replace("token_budget_session = 200", "token_budget_session = 999"),
        encoding="utf-8",
    )
    res = runner.invoke(app, ["remember", "--kind", "gotcha", "--title", "Keep me", "--body", "b", *p])
    assert res.exit_code == 0, res.output

    res = runner.invoke(app, ["init", *p])
    assert res.exit_code == 0, res.output
    assert "already initialized" in res.output
    assert "Config kept unchanged" in res.output
    assert "incremental" in res.output
    cfg = load_config(tmp_path)
    assert cfg.token_budget_session == 999  # manual edit survived
    assert cfg.mode == "light" and cfg.use_vec is False  # no flag given -> not reset to standard

    res = runner.invoke(app, ["query", "Keep me", *p])
    assert "Keep me" in res.output

    # an explicit flag changes only that setting and forces a full rebuild
    res = runner.invoke(app, ["init", "--dim", "512", *p])
    assert res.exit_code == 0, res.output
    assert "embedding_dim: 1024 -> 512" in res.output
    assert "full rebuild" in res.output
    assert load_config(tmp_path).token_budget_session == 999


def _run_hook(repo: Path, fake_bin: Path) -> None:
    env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run(["bash", str(repo / ".git" / "hooks" / "post-commit")], cwd=repo, env=env, check=True)


def _wait_for(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_git_hook_runs_a_single_indexer(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    install_git_hooks(tmp_path)
    hook = tmp_path / ".git" / "hooks" / "post-commit"
    subprocess.run(["bash", "-n", str(hook)], check=True)

    calls = tmp_path / "calls.log"
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "cognoia"
    fake.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{calls}"\n', encoding="utf-8")
    fake.chmod(0o755)
    lock = tmp_path / ".git" / "cognoia-index.lock"

    # free lock: indexes once and releases the lock
    _run_hook(tmp_path, fake_bin)
    assert _wait_for(lambda: calls.exists() and not lock.exists())
    assert calls.read_text(encoding="utf-8").splitlines() == ["index --diff"]

    # busy lock: another indexer is running, so this hook does nothing
    lock.mkdir()
    _run_hook(tmp_path, fake_bin)
    time.sleep(0.5)
    assert calls.read_text(encoding="utf-8").splitlines() == ["index --diff"]

    # abandoned lock (older than 2 h): cleared and indexing runs
    old = time.time() - 3 * 3600
    os.utime(lock, (old, old))
    _run_hook(tmp_path, fake_bin)
    assert _wait_for(lambda: len(calls.read_text(encoding="utf-8").splitlines()) == 2 and not lock.exists())
