"""ADR-037: lean MCP answers, short ids that resolve, and a token budget."""

from __future__ import annotations

import json
from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=False)


def _svc(tmp_path: Path) -> CognoiaToolService:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    callers = "\n\n".join(f"def caller_{i}_with_a_long_descriptive_name_for_budget_tests():\n    return hub()" for i in range(12))
    (tmp_path / "core.py").write_text(f"def hub():\n    return 1\n\n\n{callers}\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    return CognoiaToolService(tmp_path, embedder=FakeMultiRepEmbedder(dim=8), hub_degree_threshold=99)


def test_query_brain_hits_are_lean_and_ids_resolve(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    hit = svc.query_brain("hub")["hits"][0]
    assert hit["id"] == "core.py::hub" and hit["lines"] == "1-2"  # no "main:" prefix
    for noise in ("entity_type", "match_reason", "status", "file_path", "start_line", "title"):
        assert noise not in hit
    assert svc.inspect_context(hit["id"])["target"]["id"] == "core.py::hub"  # short id resolves
    assert svc.trace_path("core.py::caller_0_with_a_long_descriptive_name_for_budget_tests", "core.py::hub")


def test_inspect_context_groups_neighbors_and_respects_budget(tmp_path: Path) -> None:
    svc = _svc(tmp_path)
    full = svc.inspect_context("hub", token_budget=5000)
    assert list(full["neighbors"]) == ["core.py"]  # path once per file
    assert any(n.startswith("<-CALLS caller_") for n in full["neighbors"]["core.py"])
    assert "omitted" not in full

    small = svc.inspect_context("hub", token_budget=150)
    assert len(json.dumps(small, ensure_ascii=False)) // 4 <= 150
    assert "neighbors over token_budget=150" in small["omitted"]
    assert small["target"]["id"] == "core.py::hub"  # the target itself is never cut


def test_inspect_context_with_memory_id_returns_full_body(tmp_path):
    """query_brain gives a memory one line; its id passed to inspect_context gives the body,
    also for a memory anchored to no symbol (benchmark: the agent could not read the why)."""
    import subprocess

    from cognoia.agents.tool_service import CognoiaToolService

    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "s"], cwd=tmp_path, check=True)
    svc = CognoiaToolService(tmp_path)
    why = "the other library failed on the court PDFs and broke the Windows installer " * 3
    mid = svc.remember(kind="decision", title="keep PyMuPDF", what="repair with PyMuPDF", why=why)["memory_id"]

    out = svc.inspect_context(mid)
    assert out["memory"]["id"] == mid
    assert why.strip() in out["memory"]["body"]
    assert out["memory"]["targets"] == []


def test_a_heavily_used_direct_caller_is_still_listed(tmp_path: Path) -> None:
    """A CLI command or MCP tool is called from many tests, so its degree passes the hub
    threshold; it must still show up as a caller of what it calls (benchmark 2026-12-21:
    inspect_context(build_protocol_body) listed only the tests, and the agent grepped again)."""
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    users = "\n\n".join(f"def test_{i}():\n    return remember()" for i in range(14))
    (tmp_path / "app.py").write_text(
        "def build_body():\n    return 'x'\n\n\ndef remember():\n    return build_body()\n\n\n"
        f"{users}\n\n\ndef far_user():\n    return remember()\n",
        encoding="utf-8",
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    svc = CognoiaToolService(tmp_path, embedder=FakeMultiRepEmbedder(dim=8), hub_degree_threshold=12)

    res = svc.inspect_context("build_body", depth=2, token_budget=5000)
    lines = res["neighbors"]["app.py"]
    assert any(n.startswith("<-CALLS remember") for n in lines)  # direct caller kept, though a hub
    assert not any("far_user" in n or "test_" in n for n in lines)  # the walk does not go through it
