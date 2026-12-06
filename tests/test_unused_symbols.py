"""Unused functions/classes are reported per branch, without flagging code used indirectly."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.ast_engine.graph_ops import analyze_graph_diagnostics, find_unused_symbols
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB

APP = '''\
from http.server import BaseHTTPRequestHandler

import typer

cli = typer.Typer()


def used_helper(x):
    return x * 2


def entry():
    return used_helper(3)


def dead_helper():
    return "nobody calls me"


class DeadClass:
    def method_of_dead(self):
        return 1


def on_event():
    return "passed as a callback"


def register(fn):
    return fn


register(on_event)


@cli.command()
def cli_command():
    """Registered by its decorator."""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        """Called by the http.server framework."""


class Service:
    def __init__(self):
        self.ready = True


__all__ = ["entry", "Service", "Handler"]
'''

TEST_FILE = '''\
def test_something():
    assert True


def helper_only_for_tests():
    return 1
'''


def _repo(root: Path) -> pygit2.Repository:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text(APP, encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_app.py").write_text(TEST_FILE, encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    return repo


def test_reports_only_really_unused_symbols(tmp_path: Path) -> None:
    _repo(tmp_path)
    assert CliRunner().invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        names = {u["name"] for u in find_unused_symbols(db, "main")}
        assert names == {"dead_helper", "DeadClass", "method_of_dead"}, names

        report = analyze_graph_diagnostics(db, "main")
        assert report["summary"]["unused_symbols"] == 3
        assert {u["name"] for u in report["unused_symbols"]} == names

        # another branch's graph cannot be checked against files on disk: nothing reported
        assert find_unused_symbols(db, "some-other-branch") == []


def test_large_notebook_is_indexed_and_its_calls_count_as_use(tmp_path: Path) -> None:
    """A notebook heavy with outputs (plots) must still be indexed by its code cells."""
    import json as _json

    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "analysis.py").write_text(
        "def plot_zipf(texts):\n    return texts\n\n\ndef really_dead():\n    return 0\n", encoding="utf-8"
    )
    big_png = "iVBORw0KGgo" + "A" * 1_500_000  # ~1.5 MB embedded image, like a real notebook output
    nb = {
        "cells": [
            {"cell_type": "code", "source": ["from analysis import plot_zipf\n", "plot_zipf(['a'])\n"],
             "outputs": [{"output_type": "display_data", "data": {"image/png": big_png}}],
             "metadata": {}, "execution_count": 1},
        ],
        "metadata": {}, "nbformat": 4, "nbformat_minor": 5,
    }
    (tmp_path / "study.ipynb").write_text(_json.dumps(nb), encoding="utf-8")
    assert (tmp_path / "study.ipynb").stat().st_size > 1_048_576
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert CliRunner().invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        files = {r[0] for r in db.struct_conn.execute("SELECT path FROM files WHERE branch = 'main'")}
        assert "study.ipynb" in files
        assert {u["name"] for u in find_unused_symbols(db, "main")} == {"really_dead"}


def test_test_helpers_are_not_reported_as_hotspots(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "core.py").write_text("def core_step(x):\n    return x\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    calls = "\n".join(f"def test_{i}():\n    assert _builder() is not None\n" for i in range(8))
    (tmp_path / "tests" / "test_core.py").write_text(
        "from core import core_step\n\n\ndef _builder():\n    return core_step(1)\n\n\n" + calls, encoding="utf-8"
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert CliRunner().invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        report = analyze_graph_diagnostics(db, "main")
    ranked = report["chokepoints"] + report["coupling_hubs"]["high_fan_in"] + report["coupling_hubs"]["high_fan_out"]
    assert ranked, report
    assert not [e for e in ranked if str(e["file_path"]).startswith("tests/")], ranked
