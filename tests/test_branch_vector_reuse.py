"""First indexing of a new branch reuses embeddings of files identical to another branch."""

from __future__ import annotations

from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


class CountingEmbedder(FakeMultiRepEmbedder):
    def __init__(self) -> None:
        super().__init__(dim=8)
        self.encoded: list[str] = []

    def encode_code(self, texts):  # type: ignore[no-untyped-def]
        self.encoded.extend(texts)
        return super().encode_code(texts)


def _commit(repo: pygit2.Repository, msg: str) -> None:
    idx = repo.index
    idx.add_all()
    idx.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, msg, idx.write_tree(), parents)


def test_new_branch_only_encodes_changed_files(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    for i in range(5):
        (tmp_path / f"mod{i}.py").write_text(f"def func_{i}(token):\n    return token\n", encoding="utf-8")
    _commit(repo, "base")

    emb = CountingEmbedder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    encoded_on_main = len(emb.encoded)
    assert encoded_on_main >= 5

    repo.branches.local.create("feature", repo.head.peel(pygit2.Commit))
    repo.checkout(repo.branches.local["feature"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    (tmp_path / "mod0.py").write_text("def func_0_changed(token):\n    return token * 2\n", encoding="utf-8")
    _commit(repo, "change one file")

    emb.encoded.clear()
    summary = index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    assert summary.branch == "feature"
    assert summary.vectors_reused > 0
    assert emb.encoded and all("func_0_changed" in t or "mod0" in t for t in emb.encoded), emb.encoded

    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        conn = db.struct_conn
        feature_nodes = [r[0] for r in conn.execute("SELECT id FROM code_nodes WHERE branch = 'feature'")]
        with_dense = conn.execute(
            f"SELECT COUNT(*) FROM vec_dense WHERE entity_id IN ({','.join('?' * len(feature_nodes))})",
            feature_nodes,
        ).fetchone()[0]
        assert with_dense == len(feature_nodes)  # every node of the new branch is searchable
