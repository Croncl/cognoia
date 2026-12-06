"""Usage log: which memories reached the agent, and explicit feedback, stored locally."""

from __future__ import annotations

import json
from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.agents.claude_hooks import handle_session_start
from cognoia.agents.mcp_server import CognoiaToolService
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB

runner = CliRunner()


def _repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text("def charge_invoice(amount):\n    return amount\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(root)]).exit_code == 0


def test_surfacing_and_feedback_are_logged(tmp_path: Path) -> None:
    _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    used = svc.remember(
        kind="constraint", title="Invoice rounding rule", what="w", why="y", where="billing.py", learned="l",
        targets=["main:billing.py::charge_invoice"],
    )["memory_id"]
    unused = svc.remember(kind="gotcha", title="Unrelated note about logging", body="b")["memory_id"]
    handoff = svc.session_summary(goal="finish billing", next_steps=["tests"])["memory_id"]

    svc.query_brain("Invoice rounding rule", scope="memory")
    svc.inspect_context("charge_invoice")
    handle_session_start(tmp_path)
    svc.memory_ops(action="confirm", memory_id=used)

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        usage = db.memory_usage()
    assert usage[used]["surfaced"] >= 2  # query_brain + inspect_context
    assert usage[used]["feedback"] == {"confirmed": 1}
    assert usage[handoff]["surfaced"] == 1  # session start
    assert unused not in usage

    res = runner.invoke(app, ["memory", "usage", "--json", "--path", str(tmp_path)])
    rows = {r["id"]: r for r in json.loads(res.output[res.output.index("[") :])}
    assert rows[unused]["surfaced"] == 0 and rows[used]["surfaced"] >= 2


def test_usage_log_stays_out_of_the_shared_memory_db(tmp_path: Path) -> None:
    _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    svc.remember(kind="gotcha", title="Invoice note", body="b")
    svc.query_brain("Invoice note", scope="memory")
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        tables = {r[0] for r in db.mem_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "memory_events" not in tables
        assert db.struct_conn.execute("SELECT COUNT(*) FROM memory_events").fetchone()[0] >= 1


def test_doctor_does_not_flag_handoff_file_lists_as_orphans(tmp_path: Path) -> None:
    from cognoia.storage.health import run_health_check

    _repo(tmp_path)
    CognoiaToolService(tmp_path).session_summary(goal="g", files=[".cognoia/eval.jsonl", "notes/todo.txt"])
    checks = {c["name"]: c for c in run_health_check(tmp_path)["checks"]}
    assert checks["memory:orphan_anchors"]["status"] == "ok", checks["memory:orphan_anchors"]
