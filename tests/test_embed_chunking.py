"""Embedding a large repository must go in bounded chunks, each stored before the next."""

from __future__ import annotations

from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.ast_engine import indexer
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


class BatchRecorder(FakeMultiRepEmbedder):
    def __init__(self) -> None:
        super().__init__(dim=8)
        self.calls: list[int] = []

    def encode_code(self, texts):  # type: ignore[no-untyped-def]
        self.calls.append(len(texts))
        return super().encode_code(texts)


def test_code_embeddings_are_encoded_in_chunks(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(indexer, "EMBED_CHUNK", 4)
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    for i in range(10):
        (tmp_path / f"m{i}.py").write_text(f"def f_{i}(x):\n    return x\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])

    emb = BatchRecorder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)

    assert sum(emb.calls) >= 10
    assert len(emb.calls) > 1 and max(emb.calls) <= 4, emb.calls
    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        n = db.struct_conn.execute("SELECT COUNT(*) FROM vec_sparse WHERE entity_type = 'code'").fetchone()[0]
    assert n == sum(emb.calls)
