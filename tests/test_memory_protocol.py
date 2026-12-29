"""Tests for the Memory Protocol, topic keys, session handoff, curation, doctor, and chunk sync."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from cognoia.agents.claude_hooks import dispatch_hook_stdin
from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import index_repository
from cognoia.cli import app
from cognoia.config import memory_db_path
from cognoia.health import run_health_check
from cognoia.memory_engine.lifecycle import latest_session_summary, store_memory
from cognoia.memory_engine.protocol import (
    build_protocol_body,
    compare_memories,
    judge_memories,
    memory_summary,
    normalize_topic_key,
    parse_sections,
    protocol_gaps,
    suggest_topic_key,
)
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import export_chunks, import_chunks


def _repo(tmp_path: Path) -> str:
    (tmp_path / "auth.py").write_text(
        "def refresh_token(user):\n    return user\n\n\ndef login(user):\n    return refresh_token(user)\n",
        encoding="utf-8",
    )
    return index_repository(tmp_path, full=True, enable_vec=False).branch


def test_protocol_body_roundtrip_and_gaps() -> None:
    body = build_protocol_body("Added tenant check", "Tokens leaked across tenants", ["auth.py"], "Validate tenant first")
    sections = parse_sections(body)
    assert sections["what"] == "Added tenant check"
    assert sections["where"] == "- auth.py"
    assert protocol_gaps(body, "bugfix") == []
    assert protocol_gaps("tentei refatorar auth", "bugfix") == ["what", "why", "where", "learned"]
    assert normalize_topic_key("Architecture / Auth Model!") == "architecture/auth-model"


def test_rejected_is_optional_and_survives_short_summaries() -> None:
    long_what = "Kept pdfplumber for table extraction in every OCR path of the pipeline " * 3
    body = build_protocol_body(long_what, "why", "pdf.py", "lesson", rejected="pikepdf: drops encrypted xref")
    assert parse_sections(body)["rejected"] == "pikepdf: drops encrypted xref"
    assert protocol_gaps(body, "decision") == []  # rejected is not required
    for limit in (100, 120, 240):
        line = memory_summary(body, limit)
        assert len(line) <= limit and "**" not in line
        assert line.startswith("Kept pdfplumber") and line.endswith("Rejected: pikepdf: drops encrypted xref")
    assert memory_summary(build_protocol_body("Short what", "w", "x", "l"), 100) == "Short what"
    assert memory_summary("free   text\nbody", 100) == "free text body"


def test_recall_shows_rejected_alternative(tmp_path: Path) -> None:
    _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    svc.remember(
        kind="decision", title="Token refresh keeps tenant check",
        what="refresh_token validates the tenant before signing " + "x" * 150,
        why="tokens crossed tenants", where="auth.py", learned="validate first",
        rejected="caching tokens per user: leaks across tenants",
    )
    hits = svc.query_brain("token refresh tenant", scope="memory")["hits"]
    assert hits and hits[0]["summary"].endswith("Rejected: caching tokens per user: leaks across tenants")


def test_topic_key_groups_and_auto_supersedes(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        m1 = store_memory(db, kind="decision", title="Auth via JWT", body="v1", branch=branch, topic_key="architecture/auth-model")
        m2 = store_memory(db, kind="decision", title="Auth via sessions", body="v2", branch=branch, topic_key="Architecture/Auth Model")
        first, second = db.get_memory(m1), db.get_memory(m2)
        assert first.status == "superseded"
        assert second.supersedes_id == m1 and second.version == 2
        assert second.topic_key == "architecture/auth-model"
        [topic] = db.list_topics()
        assert topic["live"] == 1 and topic["total"] == 2

        sug = suggest_topic_key(db, "auth model sessions cookie", kind="decision")
        assert sug["reuse_existing"] and sug["recommended"] == "architecture/auth-model"
        fresh = suggest_topic_key(db, "Cache de embeddings em disco", kind="decision")
        assert not fresh["reuse_existing"] and fresh["new_key"].startswith("architecture/")


def test_compare_and_judge(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    target = [{"target_id": f"{branch}:auth.py::refresh_token", "target_kind": "node", "relation": "ABOUT"}]
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        a = store_memory(db, kind="gotcha", title="refresh_token needs tenant", body="Validate tenant before refresh_token call", branch=branch, targets=target)
        b = store_memory(db, kind="gotcha", title="refresh_token tenant validation", body="Always validate tenant before refresh_token", branch=branch, targets=target)
        cmp = compare_memories(db, a, b)
        assert cmp["shared_anchors"] == [f"{branch}:auth.py::refresh_token"]
        assert cmp["recommendation"]["verdict"] in ("supersedes", "related")
        assert cmp["recommendation"]["winner_id"] == b

        res = judge_memories(db, b, a, "duplicate")
        assert db.get_memory(a).status == "superseded"
        assert db.get_memory(b).supersedes_id == a
        assert res["changes"]

        c = store_memory(db, kind="decision", title="Login rate limit", body="5 tries/min", branch=branch)
        judge_memories(db, b, c, "related", topic_key="auth/login")
        assert db.get_memory(b).topic_key == db.get_memory(c).topic_key == "auth/login"
        assert judge_memories(db, b, c, "bogus")["error"]


def test_session_handoff_injected_at_session_start(tmp_path: Path) -> None:
    _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    r1 = svc.session_summary(goal="Refactor auth", completed=["tenant check"], next_steps=["add tests"])
    r2 = svc.session_summary(goal="Finish auth tests", discoveries=["login calls refresh_token"], next_steps=["open PR"], files=["auth.py"])
    assert r2["version"] == 2 and r2["topic_key"].startswith("session/")

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_memory(r1["memory_id"]).status == "superseded"
        assert latest_session_summary(db, db.get_memory(r2["memory_id"]).branch).id == r2["memory_id"]

    out = json.loads(dispatch_hook_stdin(tmp_path, "session-start", json.dumps({"source": "compact"})))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "open PR" not in ctx  # after a compaction the client's own summary covers it
    out = json.loads(dispatch_hook_stdin(tmp_path, "session-start", json.dumps({"source": "clear"})))
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "open PR" in ctx and "Refactor auth" not in ctx


def test_mcp_remember_protocol_and_memory_ops(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    assert "error" in svc.remember(kind="decision", title="empty")
    res = svc.remember(
        kind="bugfix",
        title="Tenant leak in refresh_token",
        what="Added tenant check",
        why="Tokens leaked across tenants",
        where="auth.py::refresh_token",
        learned="Validate tenant first",
        targets=[f"{branch}:auth.py::refresh_token", "main:auth.py::ghost"],
        topic_key="auth/tenant-isolation",
    )
    assert res["topic_key"] == "auth/tenant-isolation"
    assert any("Anchors not found" in w for w in res["warnings"])
    assert not any("Memory Protocol" in w for w in res["warnings"])

    assert svc.memory_ops("topics")["topics"][0]["topic_key"] == "auth/tenant-isolation"
    assert svc.memory_ops("suggest_topic", query="tenant isolation refresh")["reuse_existing"]
    assert "error" in svc.memory_ops("compare", memory_id=res["memory_id"])
    assert svc.graph_overview(mode="health")["mode"] == "health"


def test_doctor_detects_and_fixes(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        mid = db.create_memory(
            kind="decision", title="Anchored elsewhere", body="x", branch=branch,
            targets=[{"target_id": "other-branch:auth.py::login", "target_kind": "node", "relation": "ABOUT"}],
        )
        db.struct_conn.execute("DELETE FROM search_fts WHERE entity_type='memory'")
        db.struct_conn.commit()

    report = run_health_check(tmp_path)
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["fts5:memory_drift"]["status"] == "warn"
    assert by_name["memory:orphan_anchors"]["items"][0]["rebind_to"] == f"{branch}:auth.py::login"

    fixed = run_health_check(tmp_path, fix=True)
    assert len(fixed["fixed"]) == 2
    again = {c["name"]: c["status"] for c in run_health_check(tmp_path)["checks"]}
    assert again["fts5:memory_drift"] == again["memory:orphan_anchors"] == "ok"
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_memory(mid).links[0]["target_id"] == f"{branch}:auth.py::login"

    res = CliRunner().invoke(app, ["doctor", "--json", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["health"]["status"] in ("ok", "warn")


def test_schema_migration_adds_topic_key(tmp_path: Path) -> None:
    path = memory_db_path(tmp_path)
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE memories (id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'symbol',"
        " title TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',"
        " version INTEGER NOT NULL DEFAULT 1, supersedes_id TEXT, branch TEXT NOT NULL, commit_sha TEXT,"
        " created_at TEXT NOT NULL, revalidated_at TEXT);"
        "INSERT INTO memories(id, kind, title, body, branch, created_at) VALUES ('01OLD', 'decision', 'old', 'b', 'main', '2025');"
        "PRAGMA user_version = 1;"
    )
    conn.close()
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        old = db.get_memory("01OLD")
        assert old is not None and old.topic_key is None
        assert int(db.mem_conn.execute("PRAGMA user_version").fetchone()[0]) == 2


def test_chunk_sync_append_only_roundtrip(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    chunks = tmp_path / "chunks"
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        m1 = store_memory(db, kind="decision", title="A", body="a", branch=branch, topic_key="t/a")
        first = export_chunks(db, chunks)
        assert first["records"] == 1
        assert export_chunks(db, chunks)["written"] is None  # nothing changed
        store_memory(db, kind="decision", title="A2", body="a2", branch=branch, topic_key="t/a")
        second = export_chunks(db, chunks)
        assert second["records"] == 2 and second["chunks"] == 2  # new memory + m1 now superseded

    other = tmp_path / "clone"
    other.mkdir()
    with CognoiaDB(other, enable_vec=False) as db2:
        counts = import_chunks(db2, chunks)
        assert counts["imported"] == 2
        assert db2.get_memory(m1).status == "superseded"
        assert db2.get_topic_head("t/a").title == "A2"
        assert import_chunks(db2, chunks)["imported"] == 0


def test_remember_stores_short_ids_and_bare_names_as_full_ids(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    svc = CognoiaToolService(tmp_path)
    res = svc.remember(
        kind="decision", title="Login calls refresh", what="w", why="y", where="auth.py", learned="l",
        targets=["auth.py::login", "refresh_token", "nope"],
    )
    assert res["warnings"] == ["Anchors not found in the current graph (will never go stale): ['nope']"]
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        stored = sorted(lnk["target_id"] for lnk in db.get_memory(res["memory_id"]).links)
        assert stored == [f"{branch}:auth.py::login", f"{branch}:auth.py::refresh_token", "nope"]
        old = db.create_memory(  # saved before the fix: short id, unresolved
            kind="decision", title="Old short anchor", body="x", branch=branch,
            targets=[{"target_id": "auth.py::login", "target_kind": "node", "relation": "ABOUT"}],
        )
    items = {c["name"]: c for c in run_health_check(tmp_path)["checks"]}["memory:orphan_anchors"]["items"]
    assert {"rebind_to": f"{branch}:auth.py::login", "target_id": "auth.py::login"}.items() <= next(
        i for i in items if i["memory_id"] == old
    ).items()
    run_health_check(tmp_path, fix=True)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_memory(old).links[0]["target_id"] == f"{branch}:auth.py::login"
