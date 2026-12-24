"""ADR-035: uncommitted edits reach the graph before a query; memory nudge after edits."""

from __future__ import annotations

import time
from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.agents.claude_hooks import handle_prompt_submit, handle_session_start
from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine import refresh
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=False)


def _repo(tmp_path: Path) -> pygit2.Repository:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "svc.py").write_text(
        "def carregar():\n    return 1\n\n\ndef ingerir():\n    return carregar()\n", encoding="utf-8"
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    return repo


def _service(root: Path) -> CognoiaToolService:
    return CognoiaToolService(root, embedder=FakeMultiRepEmbedder(dim=8))


def test_query_sees_uncommitted_edits_and_new_files(tmp_path: Path) -> None:
    _repo(tmp_path)
    # 3 lines inserted above `ingerir`, plus a brand-new module, none of it committed
    (tmp_path / "svc.py").write_text(
        "import os\n\n\ndef carregar():\n    return 1\n\n\ndef ingerir():\n    return carregar()\n",
        encoding="utf-8",
    )
    (tmp_path / "texto.py").write_text("def sem_acento(t):\n    return t\n", encoding="utf-8")

    svc = _service(tmp_path)
    res = svc.inspect_context("ingerir")
    assert res["target"]["lines"].startswith("8-")  # was 5 in the indexed version
    assert "note" not in res
    assert svc.inspect_context("sem_acento")["found"]

    with CognoiaDB(tmp_path, config=CFG, enable_vec=False) as db:
        files = db.get_files_map("main")
    assert files["texto.py"]["file_hash"].startswith(refresh.LITE_PREFIX)

    # The next real index reprocesses lite files in full (embeddings) and stores real hashes.
    summary = index_repository(tmp_path, enable_vec=False, cfg=CFG)
    assert summary.files_indexed == 2
    with CognoiaDB(tmp_path, config=CFG, enable_vec=False) as db:
        files = db.get_files_map("main")
    assert not any(str(r["file_hash"]).startswith(refresh.LITE_PREFIX) for r in files.values())


def test_editing_a_symbol_with_a_memory_neither_waits_nor_loses_the_refresh(tmp_path: Path) -> None:
    # flagging the memory waited 5 s for the refresh's own lock, then the refresh was dropped
    _repo(tmp_path)
    svc = _service(tmp_path)
    mem = svc.remember(kind="gotcha", title="t", body="b", targets=["svc.py::carregar"])["memory_id"]
    (tmp_path / "svc.py").write_text("X = 1\n\n\ndef carregar():\n    return 2\n", encoding="utf-8")
    started = time.perf_counter()
    res = svc.inspect_context("carregar")
    assert time.perf_counter() - started < 3
    assert "note" not in res and res["target"]["lines"] == "4-5"
    with CognoiaDB(tmp_path, config=CFG, enable_vec=False) as db:
        record = db.get_memory(mem)
    assert record is not None and record.status == "needs_review"


def test_unrefreshable_changes_are_flagged_stale(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _repo(tmp_path)
    (tmp_path / "svc.py").write_text(
        "\n\ndef carregar():\n    return 1\n\n\ndef ingerir():\n    return carregar()\n", encoding="utf-8"
    )
    monkeypatch.setattr(refresh, "_indexer_running", lambda root: True)  # Git hook mid-index

    res = _service(tmp_path).inspect_context("ingerir")
    assert res["target"]["stale"] is True
    assert "line ranges may be off" in res["note"]
    hits = _service(tmp_path).query_brain("ingerir carregar")["hits"]
    assert any(h.get("stale") for h in hits if h["id"].startswith("svc.py::"))


def test_refresh_never_stores_content_older_than_the_disk(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Agent B read a file, agent A rewrote it: B must not commit the old version over A's."""
    _repo(tmp_path)
    target = tmp_path / "corrida.py"
    target.write_text("def versao_um():\n    return 1\n", encoding="utf-8")
    with CognoiaDB(tmp_path, config=CFG, enable_vec=False) as db:
        items, _ = refresh.changed_paths(tmp_path, db, "main", CFG)  # B reads version 1
        target.write_text("def versao_dois():\n    return 2\n", encoding="utf-8")  # A writes version 2
        done, failed = refresh.store_items(db, "main", items)
        assert "corrida.py" not in done and "corrida.py" in failed
        assert not db.find_nodes_by_name("versao_um", branch="main")

    res = _service(tmp_path).inspect_context("versao_dois")  # A's own query stores version 2
    assert res["found"]


def test_new_symbol_in_a_deferred_file_is_not_a_silent_miss(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """While an indexer runs the refresh defers; a MISS must say which edits it did not see."""
    _repo(tmp_path)
    (tmp_path / "novo.py").write_text("def recem_escrito():\n    return 2\n", encoding="utf-8")
    monkeypatch.setattr(refresh, "_indexer_running", lambda root: True)

    svc = _service(tmp_path)
    res = svc.query_brain("recem_escrito")
    assert not any("recem_escrito" in str(h) for h in res["hits"])
    assert res["pending"] == ["novo.py"]
    assert "not in the graph yet" in res["note"]
    missing = svc.inspect_context("recem_escrito")
    assert missing["found"] is False
    assert missing["pending"] == ["novo.py"]


def test_memory_nudge_after_several_edits_without_remember(tmp_path: Path) -> None:
    _repo(tmp_path)
    handle_session_start(tmp_path, "startup")
    assert not handle_prompt_submit(tmp_path, "ok").get("nudged")

    for name in ("a.py", "b.py", "c.py"):  # written by any tool, scripts included
        (tmp_path / name).write_text(f"def f_{name[0]}():\n    return 1\n", encoding="utf-8")
    res = handle_prompt_submit(tmp_path, "ok")
    assert res["nudged"] and "mcp__cognoia__remember" in res["text"]
    assert not handle_prompt_submit(tmp_path, "ok").get("nudged")  # once, not every prompt

    # Saving a memory resets the count: two more edits are not enough for a new nudge.
    for name in ("d.py", "e.py", "f.py"):
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    _service(tmp_path).remember(
        kind="decision", title="Split helpers", what="moved", why="cycle", where="d.py", learned="-",
    )
    (tmp_path / "g.py").write_text("y = 2\n", encoding="utf-8")
    assert not handle_prompt_submit(tmp_path, "ok").get("nudged")
