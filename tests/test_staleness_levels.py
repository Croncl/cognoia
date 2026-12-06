"""Tests for two-level AST-anchored staleness (`needs_review` vs `stale`)."""

from __future__ import annotations

from pathlib import Path

from syngraph.ast_engine.indexer import index_repository
from syngraph.storage.db import SynGraphDB, utc_now_iso


def test_signature_vs_body_staleness_levels(tmp_path: Path) -> None:
    auth_file = tmp_path / "service.py"
    auth_file.write_text(
        "def refresh_token(user_id: str) -> str:\n"
        "    return f'tok:{user_id}'\n",
        encoding="utf-8",
    )

    s1 = index_repository(tmp_path, full=True, enable_vec=False)
    node_id = f"{s1.branch}:service.py::refresh_token"

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        sym_mem = db.create_memory(
            kind="constraint",
            title="Validate user_id format",
            body="user_id must be UUIDv4.",
            branch=s1.branch,
            scope="symbol",
            targets=[{"target_id": node_id, "target_kind": "node", "relation": "CONSTRAINS"}],
        )
        global_mem = db.create_memory(
            kind="constraint",
            title="Never cache auth responses",
            body="Disable HTTP caching on auth endpoints.",
            branch=s1.branch,
            scope="global",
        )

    # Change 1: body only, identical signature -> `needs_review`
    auth_file.write_text(
        "def refresh_token(user_id: str) -> str:\n"
        "    cleaned = user_id.strip()\n"
        "    return f'tok:{cleaned}'\n",
        encoding="utf-8",
    )
    s2 = index_repository(tmp_path, full=False, enable_vec=False)
    assert s2.needs_review_triggered == 1
    assert s2.stale_triggered == 0

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        m_sym = db.get_memory(sym_mem)
        m_glb = db.get_memory(global_mem)
        assert m_sym is not None and m_sym.status == "needs_review"
        assert m_glb is not None and m_glb.status == "active"

    # Change 2: signature changed (added tenant_id parameter) -> `stale`
    auth_file.write_text(
        "def refresh_token(user_id: str, tenant_id: str) -> str:\n"
        "    cleaned = user_id.strip()\n"
        "    return f'{tenant_id}:{cleaned}'\n",
        encoding="utf-8",
    )
    s3 = index_repository(tmp_path, full=False, enable_vec=False)
    assert s3.stale_triggered == 1

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        m_sym = db.get_memory(sym_mem)
        m_glb = db.get_memory(global_mem)
        assert m_sym is not None and m_sym.status == "stale"
        assert m_glb is not None and m_glb.status == "active"

        # Revalidate memory back to active
        db.update_memory_status(sym_mem, "active", revalidated_at=utc_now_iso())
        m_reval = db.get_memory(sym_mem)
        assert m_reval is not None
        assert m_reval.status == "active"
        assert m_reval.revalidated_at is not None
