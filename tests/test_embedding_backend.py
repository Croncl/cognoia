"""ONNX batching invariance and the search-time guard against vectors from another backend
(ADR-067). Backend choice and the re-encode on switch are in test_onnx_backend.py."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.config import CognoiaConfig, save_config
from cognoia.memory_engine.embeddings import OnnxBGEM3Embedder
from cognoia.storage.db import CognoiaDB


class _Enc:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids


class _Tok:
    def __init__(self, table: dict[str, list[int]]) -> None:
        self.table = table

    def enable_truncation(self, max_length: int) -> None:
        pass

    def encode_batch(self, texts: list[str]) -> list[_Enc]:
        return [_Enc(self.table[t]) for t in texts]


class _Session:
    """Echoes the batch: dense = [len, 1, 0...], sparse weight = token id / 10, colbert = one-hot."""

    def __init__(self) -> None:
        self.batches: list[tuple[np.ndarray, np.ndarray]] = []

    def run(self, _outputs, feeds):  # type: ignore[no-untyped-def]
        ids, mask = feeds["input_ids"], feeds["attention_mask"]
        self.batches.append((ids.copy(), mask.copy()))
        b, t = ids.shape
        dense = np.zeros((b, 4), dtype=np.float32)
        dense[:, 0] = mask.sum(axis=1)
        dense[:, 1] = 1.0
        sparse = (ids.astype(np.float32) / 10.0)[:, :, None] * mask[:, :, None]
        colbert = np.zeros((b, t, 4), dtype=np.float32)
        colbert[:, :, 0] = 1.0
        return dense, sparse, colbert


def _embedder(table: dict[str, list[int]], batch: int) -> tuple[OnnxBGEM3Embedder, _Session]:
    emb = OnnxBGEM3Embedder(dim=4, batch_size=batch)
    session = _Session()
    emb._session = session
    emb._tokenizer = _Tok(table)
    emb._skip_ids = {0, 2}  # <s>, </s>
    emb._pad_id = 1
    return emb, session


def test_onnx_batch_size_does_not_change_results() -> None:
    table = {"a": [0, 5, 6, 2], "b": [0, 8, 2], "c": [0, 3, 3, 3, 4, 2]}
    one, _ = _embedder(table, batch=1)
    many, _ = _embedder(table, batch=8)
    texts = ["a", "b", "c"]
    for (d1, s1, _), (d2, s2, _) in zip(one._run(texts, 16), many._run(texts, 16), strict=True):
        assert d1 == pytest.approx(d2)
        assert s1 == s2
    assert one.encode_code([]).dense == [] and one.encode_memories([]) == []


def test_search_ignores_vectors_from_another_backend(tmp_path: Path) -> None:
    from cognoia.memory_engine.retriever import HybridRetriever

    cfg = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)
    save_config(tmp_path, cfg)
    emb = FakeMultiRepEmbedder(dim=8)
    asked: list[str] = []
    real_query = emb.encode_query
    emb.encode_query = lambda q, **kw: (asked.append(q), real_query(q, **kw))[1]  # type: ignore[method-assign]
    emb.vector_id = "onnx:x\0BAAI/bge-m3\0008"  # type: ignore[attr-defined]
    emb.legacy_vector_id = "BAAI/bge-m3\0008"  # type: ignore[attr-defined]

    with CognoiaDB(tmp_path, config=cfg, enable_vec=True) as db:
        retriever = HybridRetriever(db, emb)
        retriever.search("parse the config", branch="main")
        assert asked == []  # no meta: vectors from before ADR-067 are FlagEmbedding's

        db.set_meta("vec_model", "onnx:x\0BAAI/bge-m3\0008")
        retriever.search("parse the config", branch="main")
        assert len(asked) == 1  # same backend: vectors are used

        db.set_meta("vec_model", "BAAI/bge-m3\0008")
        retriever.search("parse the config", branch="main")
        assert len(asked) == 1  # stored by FlagEmbedding, query by ONNX: lexical only
