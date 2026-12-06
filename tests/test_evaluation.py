"""`cognoia eval`: metrics are computed from real searches against known answers."""

from __future__ import annotations

import json
from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.memory_engine.evaluation import EvalCase, load_cases, run_eval
from cognoia.storage.db import CognoiaDB

runner = CliRunner()


def _repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text(
        "def charge_invoice(amount):\n    return amount\n\n\ndef refund_payment(amount):\n    return -amount\n",
        encoding="utf-8",
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(root)]).exit_code == 0


def test_metrics_reflect_hits_and_misses(tmp_path: Path) -> None:
    _repo(tmp_path)
    cases = [
        EvalCase("charge_invoice", ["billing.py::charge_invoice"], "code"),
        EvalCase("refund_payment", ["billing.py::refund_payment"], "code"),
        EvalCase("something that does not exist anywhere", ["billing.py::nope"], "code"),
    ]
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        [fts] = run_eval(db, cases, branch="main", embedder=None, limit=3)
        # vector modes are skipped, not faked, when there is no embedder
        assert [r.mode for r in run_eval(db, cases, branch="main", embedder=None)] == ["fts"]
    assert fts.cases == 3
    assert round(fts.hitk, 2) == round(2 / 3, 2) and round(fts.hit1, 2) == round(2 / 3, 2)
    assert round(fts.mrr, 2) == round(2 / 3, 2)
    assert fts.misses == ["something that does not exist anywhere"]


def test_cli_add_and_run(tmp_path: Path) -> None:
    _repo(tmp_path)
    p = ["--path", str(tmp_path)]
    assert runner.invoke(app, ["eval", "run", *p]).exit_code == 1  # no cases yet
    res = runner.invoke(app, ["eval", "add", "charge_invoice", "--expect", "charge_invoice", "--scope", "code", *p])
    assert res.exit_code == 0, res.output
    assert len(load_cases(tmp_path / ".cognoia" / "eval.jsonl")) == 1

    res = runner.invoke(app, ["eval", "run", "--json", *p])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output[res.output.index("[") :])
    assert data[0]["mode"] == "fts" and data[0]["hitk"] == 1.0
