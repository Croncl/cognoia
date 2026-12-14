"""Each branch has its own graph: nothing from another branch may leak into results.

Two branches hold different code. While on `main`, every read path (lexical, sparse and
dense search, prompt recall, MCP tools, viewer) must only return `main:` code nodes.
Graphs of deleted branches are pruned, but a branch that still exists on a remote is kept.
"""

from __future__ import annotations

import json
from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.agents.claude_hooks import handle_prompt_submit
from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import find_stale_branches, index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import build_viewer_payload

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


def _commit(repo: pygit2.Repository, msg: str) -> None:
    idx = repo.index
    idx.add_all()
    idx.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, msg, idx.write_tree(), parents)


def _checkout(repo: pygit2.Repository, name: str) -> None:
    ref = repo.branches.local[name]
    repo.checkout(ref, strategy=pygit2.enums.CheckoutStrategy.FORCE)


def _index(root: Path, embedder: FakeMultiRepEmbedder):
    return index_repository(root, full=False, enable_vec=True, cfg=CFG, embedder=embedder)


def _code_ids(payload: object) -> set[str]:
    """Every `branch:path::symbol` id found anywhere in a JSON-like payload."""
    text = json.dumps(payload, default=str)
    return {tok.strip('"') for tok in text.split() if "::" in tok and ":" in tok.split("::")[0]}


def _setup_two_branches(root: Path) -> tuple[pygit2.Repository, FakeMultiRepEmbedder]:
    repo = pygit2.init_repository(str(root), initial_head="main")
    save_config(root, CFG)
    ensure_gitignore_entries(root)  # as `cognoia init` does: structure.db is never committed
    emb = FakeMultiRepEmbedder(dim=8)

    (root / "auth.py").write_text(
        "def login_token_main(token):\n    return refresh_session_main(token)\n\n"
        "def refresh_session_main(token):\n    return token\n",
        encoding="utf-8",
    )
    _commit(repo, "main code")
    _index(root, emb)

    repo.branches.local.create("feature", repo.head.peel(pygit2.Commit))
    _checkout(repo, "feature")
    (root / "auth.py").write_text(
        "def login_token_feature(token):\n    return refresh_session_feature(token)\n\n"
        "def refresh_session_feature(token):\n    return token\n",
        encoding="utf-8",
    )
    _commit(repo, "feature code")
    _index(root, emb)

    _checkout(repo, "main")
    _index(root, emb)
    return repo, emb


def test_reads_on_main_never_return_feature_code(tmp_path: Path) -> None:
    _, emb = _setup_two_branches(tmp_path)

    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        assert set(db.list_indexed_branches()) == {"main", "feature"}  # both graphs exist

        retriever = HybridRetriever(db, embedder=emb)
        for query in ("login token session", "refresh session", "login_token_feature"):
            res = retriever.search(query, branch="main", scope="code", limit=6)
            ids = [h.entity_id for h in res.hits]
            assert all(i.startswith("main:") for i in ids), (query, ids)
            channels = {c for h in res.hits for c in h.match_reason.split("+")}
            if query == "login token session":  # the vector channels really ran
                assert {"dense", "sparse"} & channels, channels
                assert any("login_token_main" in i for i in ids)

    recall = handle_prompt_submit(tmp_path, "how does login_token work with refresh session", embedder=emb)
    assert "feature" not in recall["text"]

    svc = CognoiaToolService(tmp_path, embedder=emb)
    for payload in (
        svc.query_brain("login token session", scope="code"),
        svc.inspect_context("login_token_main"),
        svc.inspect_context("login_token_feature"),
        build_viewer_payload(tmp_path),
    ):
        leaked = {i for i in _code_ids(payload) if i.startswith("feature:")}
        assert not leaked, leaked


def test_deleted_branch_graph_is_pruned_but_remote_branches_are_kept(tmp_path: Path) -> None:
    repo, emb = _setup_two_branches(tmp_path)

    # `feature` still exists on the remote: keep its graph even after deleting it locally
    feature_tip = repo.branches.local["feature"].target
    repo.references.create("refs/remotes/origin/feature", feature_tip)
    repo.branches.local.delete("feature")
    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        assert find_stale_branches(db, tmp_path, "main") == []

    # gone everywhere: the next index run drops its whole graph
    repo.references.delete("refs/remotes/origin/feature")
    summary = _index(tmp_path, emb)
    assert summary.branches_pruned == ["feature"]

    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        assert db.list_indexed_branches() == ["main"]
        conn = db.struct_conn
        for table in ("code_nodes", "search_fts", "vec_sparse", "vec_dense"):
            col = "id" if table == "code_nodes" else "entity_id"
            left = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} LIKE 'feature:%'").fetchone()[0]
            assert left == 0, table
        main_nodes = conn.execute("SELECT COUNT(*) FROM code_nodes WHERE branch = 'main'").fetchone()[0]
        assert main_nodes > 0
