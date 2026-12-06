"""End-to-end CLI smoke tests using Typer CliRunner."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from syngraph.cli import app

runner = CliRunner()


def test_cli_init_remember_query_stale_sync_and_hooks(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    cfg = repo.config
    cfg["user.name"] = "CLI Tester"
    cfg["user.email"] = "cli@example.com"

    mod = tmp_path / "app.py"
    mod.write_text("def compute(x: int) -> int:\n    return x * 2\n", encoding="utf-8")

    idx = repo.index
    idx.add_all()
    idx.write()
    tree = idx.write_tree()
    sig = pygit2.Signature("CLI Tester", "cli@example.com")
    repo.create_commit("HEAD", sig, sig, "init", tree, [])

    res = runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert (tmp_path / ".syngraph" / "config.toml").exists()

    res_rem = runner.invoke(
        app,
        [
            "remember",
            "--kind",
            "gotcha",
            "--title",
            "Avoid negative x",
            "--body",
            "compute assumes x >= 0",
            "--target",
            "main:app.py::compute",
            "--path",
            str(tmp_path),
        ],
    )
    assert res_rem.exit_code == 0, res_rem.output

    res_q = runner.invoke(app, ["query", "compute", "--path", str(tmp_path)])
    assert res_q.exit_code == 0, res_q.output
    assert "Avoid negative x" in res_q.output

    res_exp = runner.invoke(app, ["sync", "export", "--path", str(tmp_path)])
    assert res_exp.exit_code == 0, res_exp.output
    assert (tmp_path / ".syngraph" / "memories.jsonl").exists()

    res_hook_in = runner.invoke(app, ["hooks", "git", "install", "--path", str(tmp_path)])
    assert res_hook_in.exit_code == 0, res_hook_in.output
    assert (tmp_path / ".git" / "hooks" / "post-commit").exists()

    res_hook_out = runner.invoke(app, ["hooks", "git", "uninstall", "--path", str(tmp_path)])
    assert res_hook_out.exit_code == 0, res_hook_out.output
    assert not (tmp_path / ".git" / "hooks" / "post-commit").exists()
