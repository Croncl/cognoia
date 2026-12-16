"""Tests for the ONNX BGE-M3 backend, backend selection, and vector-space migration (ADR-067)."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pygit2
import pytest
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.ast_engine import indexer
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, load_config, save_config
from cognoia.memory_engine import embeddings as emb
from cognoia.memory_engine.embeddings import (
    ONNX_MODEL,
    BGEM3Embedder,
    OnnxBGEM3Embedder,
    get_embedder,
    resolve_backend,
    vector_model_id,
)
from cognoia.memory_engine.lifecycle import store_memory
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")


def _mock_installed(monkeypatch: pytest.MonkeyPatch, present: set[str]) -> None:
    monkeypatch.setattr(emb, "_installed", lambda mod: mod in present)


def test_resolve_backend_prefers_flagembedding_and_respects_explicit_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    onnx_mods = {"onnxruntime", "tokenizers", "huggingface_hub"}
    both = onnx_mods | {"FlagEmbedding"}

    # With both installed, auto keeps FlagEmbedding: ONNX int8 loses 2.3 points of hit@6 (ADR-067).
    _mock_installed(monkeypatch, both)
    assert resolve_backend(CognoiaConfig(embedding_backend="auto")) == "flagembedding"
    assert resolve_backend(CognoiaConfig(embedding_backend="flagembedding")) == "flagembedding"
    assert resolve_backend(CognoiaConfig(embedding_backend="onnx")) == "onnx"

    # Explicit onnx never falls back to FlagEmbedding.
    _mock_installed(monkeypatch, {"FlagEmbedding"})
    assert resolve_backend(CognoiaConfig(embedding_backend="auto")) == "flagembedding"
    assert resolve_backend(CognoiaConfig(embedding_backend="onnx")) is None

    # Explicit flagembedding never falls back to ONNX either.
    _mock_installed(monkeypatch, onnx_mods)
    assert resolve_backend(CognoiaConfig(embedding_backend="flagembedding")) is None
    assert resolve_backend(CognoiaConfig(embedding_backend="auto")) == "onnx"

    _mock_installed(monkeypatch, set())
    assert resolve_backend(CognoiaConfig(embedding_backend="auto")) is None


def test_vector_model_id_keeps_legacy_form_for_flagembedding(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_installed(monkeypatch, {"FlagEmbedding"})
    cfg_fe = CognoiaConfig(embedding_model="BAAI/bge-m3", embedding_dim=512, embedding_backend="flagembedding")
    assert vector_model_id(cfg_fe) == "BAAI/bge-m3\x00512"

    _mock_installed(monkeypatch, {"onnxruntime", "tokenizers", "huggingface_hub"})
    cfg_onnx = CognoiaConfig(embedding_model="BAAI/bge-m3", embedding_dim=512, embedding_backend="onnx")
    assert vector_model_id(cfg_onnx) == f"onnx:{ONNX_MODEL}\x00BAAI/bge-m3\x00512"


def test_get_embedder_selects_backend_or_errors_when_required(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_installed(monkeypatch, {"onnxruntime", "tokenizers", "huggingface_hub"})
    assert get_embedder(CognoiaConfig(use_vec=False)) is None
    assert isinstance(get_embedder(CognoiaConfig(embedding_backend="auto")), OnnxBGEM3Embedder)

    _mock_installed(monkeypatch, {"FlagEmbedding"})
    assert isinstance(get_embedder(CognoiaConfig(embedding_backend="auto")), BGEM3Embedder)

    _mock_installed(monkeypatch, set())
    assert get_embedder(CognoiaConfig(embedding_backend="auto"), require_vec=False) is None
    with pytest.raises(RuntimeError, match=r"cognoia\[onnx\]"):
        get_embedder(CognoiaConfig(embedding_backend="auto"), require_vec=True)


def _install_fake_onnx_runtime(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Register fake `onnxruntime`, `tokenizers`, `huggingface_hub` modules; returns batch shapes seen."""
    batch_shapes: list[tuple[int, int]] = []
    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3}

    class FakeTokenizer:
        @classmethod
        def from_file(cls, _path: str) -> FakeTokenizer:
            return cls()

        def token_to_id(self, token: str) -> int | None:
            return vocab.get(token)

        def no_padding(self) -> None:
            return None

        def enable_truncation(self, *, max_length: int) -> None:
            self.max_length = max_length

        def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
            out = []
            for text in texts:
                tokens = [0]
                for word in text.split():
                    if word == "dup":
                        tokens.extend([10, 10])
                    elif word == "neg":
                        tokens.append(11)
                    else:
                        tokens.append(100 + (sum(ord(c) for c in word) % 50))
                tokens.append(2)
                out.append(SimpleNamespace(ids=tokens[: self.max_length]))
            return out

    class FakeSessionOptions:
        intra_op_num_threads: int = 1
        inter_op_num_threads: int = 1

    class FakeInferenceSession:
        def __init__(self, _path: str, **_kwargs: object) -> None:
            pass

        def run(self, _outputs: object, feed: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            ids = feed["input_ids"]
            mask = feed["attention_mask"]
            batch_shapes.append(ids.shape)
            bsz, width = ids.shape
            dense = np.zeros((bsz, 8), dtype=np.float32)
            sparse = np.zeros((bsz, width, 1), dtype=np.float32)
            colbert = np.zeros((bsz, width, 4), dtype=np.float32)
            for r in range(bsz):
                n = int(mask[r].sum())
                # First token id makes each text's dense vector distinguishable and unnormalized.
                tok_val = float(ids[r, 1]) if n > 1 else 1.0
                dense[r, 0] = tok_val
                dense[r, 1] = 2.0
                for c in range(n):
                    tid = int(ids[r, c])
                    if tid == 10:
                        # Repeat token 10 with increasing weight to verify max-weight dedupe.
                        sparse[r, c, 0] = 0.4 + 0.3 * c
                    elif tid == 11:
                        sparse[r, c, 0] = -0.5  # negative weight must be ignored
                    else:
                        sparse[r, c, 0] = 0.8
                    colbert[r, c, 0] = 1.0 if tid >= 100 else 0.1
                    colbert[r, c, 1] = float(tid % 5)
            return dense, sparse, colbert

    fake_ort = ModuleType("onnxruntime")
    fake_ort.SessionOptions = FakeSessionOptions  # type: ignore[attr-defined]
    fake_ort.InferenceSession = FakeInferenceSession  # type: ignore[attr-defined]

    fake_tok = ModuleType("tokenizers")
    fake_tok.Tokenizer = FakeTokenizer  # type: ignore[attr-defined]

    fake_hf = ModuleType("huggingface_hub")
    fake_hf.hf_hub_download = lambda _repo, filename: f"/tmp/fake/{filename}"  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok)
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)
    return batch_shapes


def test_onnx_embedder_batching_normalization_sparse_and_colbert(monkeypatch: pytest.MonkeyPatch) -> None:
    shapes = _install_fake_onnx_runtime(monkeypatch)
    embedder = OnnxBGEM3Embedder(dim=4, batch_size=2)

    assert embedder.encode_code([]) == emb.EncodedBatch(dense=[], sparse=[])
    assert embedder.encode_memories([]) == []
    assert embedder.rerank_colbert("q", []) == []

    # Short then long then dup: longest-first sorts into [long+dup] (width 6) and [short] (width 3).
    code_batch = embedder.encode_code(["short", "a b c d", "dup neg"])
    assert shapes == [(2, 6), (1, 3)]
    assert len(code_batch.dense) == 3
    for vec in code_batch.dense:
        assert len(vec) == 4
        assert math.isclose(math.sqrt(sum(v * v for v in vec)), 1.0, rel_tol=1e-5)

    # Order must match input even though batching ran longest-first.
    short_dense = embedder.encode_memories(["short"])[0]
    assert code_batch.dense[0] == pytest.approx(short_dense)

    # Special tokens (0, 2) and negative weight (11) must be excluded; token 10 keeps max weight.
    dup_sparse = code_batch.sparse[2]
    assert "0" not in dup_sparse and "2" not in dup_sparse and "11" not in dup_sparse
    assert dup_sparse["10"] == pytest.approx(1.0)

    d_only, s_only = embedder.encode_query("short", include_dense=True, include_sparse=False)
    assert d_only is not None and s_only == {}
    d_none, s_full = embedder.encode_query("short", include_dense=False, include_sparse=True)
    assert d_none is None and len(s_full) == 1

    scores = embedder.rerank_colbert("short", ["short", "dup neg"])
    assert len(scores) == 2
    assert scores[0] > scores[1]


def test_config_round_trip_embedding_backend(tmp_path: Path) -> None:
    cfg = CognoiaConfig(embedding_backend="onnx", embedding_dim=512)
    save_config(tmp_path, cfg)
    loaded = load_config(tmp_path)
    assert loaded.embedding_backend == "onnx"
    assert loaded.embedding_dim == 512


def _commit(repo: pygit2.Repository, msg: str) -> None:
    idx = repo.index
    idx.add_all()
    idx.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, msg, idx.write_tree(), parents)


def test_switching_embedding_backend_drops_old_vectors_and_reencodes_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_fe = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True, embedding_backend="flagembedding")
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, cfg_fe)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "app.py").write_text("def greet(name):\n    return f'hi {name}'\n", encoding="utf-8")
    _commit(repo, "init")

    _mock_installed(monkeypatch, {"FlagEmbedding"})
    fe_embedder = FakeMultiRepEmbedder(dim=8)
    monkeypatch.setattr(indexer, "get_embedder", lambda _cfg: fe_embedder)
    index_repository(tmp_path, enable_vec=True, cfg=cfg_fe)

    repo.branches.local.create("feature", repo.head.peel(pygit2.Commit))
    repo.checkout(repo.branches.local["feature"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    (tmp_path / "feat.py").write_text("def extra():\n    return 42\n", encoding="utf-8")
    _commit(repo, "feature work")
    index_repository(tmp_path, enable_vec=True, cfg=cfg_fe)

    repo.checkout(repo.branches.local["main"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    with CognoiaDB(tmp_path, config=cfg_fe, enable_vec=True) as db:
        store_memory(
            db,
            branch="main",
            kind="decision",
            title="Greeting rule",
            body="Always greet users by name.",
            embedder=fe_embedder,
        )
        assert db.get_meta("vec_model") == "BAAI/bge-m3\x008"
        assert db.struct_conn.execute("SELECT COUNT(*) FROM vec_keys").fetchone()[0] >= 3

    # Switch to ONNX on main: old vectors across branches are dropped, main + memories re-encode,
    # and feature is marked vec_pending until indexed under the new backend.
    _mock_installed(monkeypatch, {"onnxruntime", "tokenizers", "huggingface_hub"})
    cfg_onnx = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True, embedding_backend="onnx")
    save_config(tmp_path, cfg_onnx)
    onnx_embedder = FakeMultiRepEmbedder(dim=8)
    monkeypatch.setattr(indexer, "get_embedder", lambda _cfg: onnx_embedder)

    summary = index_repository(tmp_path, enable_vec=True, cfg=cfg_onnx)
    assert summary.memories_backfilled == 1
    with CognoiaDB(tmp_path, config=cfg_onnx, enable_vec=True) as db:
        assert db.get_meta("vec_model") == f"onnx:{ONNX_MODEL}\x00BAAI/bge-m3\x008"
        assert db.get_meta("vec_pending:main") is None
        assert db.get_meta("vec_pending:feature") == "model-changed"
        main_nodes = db.struct_conn.execute("SELECT COUNT(*) FROM code_nodes WHERE branch = 'main'").fetchone()[0]
        assert db.struct_conn.execute("SELECT COUNT(*) FROM vec_keys").fetchone()[0] == main_nodes
        assert db.get_memories_missing_dense_vec() == []

    # Switching back to feature finishes its pending vectors under the new space.
    repo.checkout(repo.branches.local["feature"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    index_repository(tmp_path, enable_vec=True, cfg=cfg_onnx)
    with CognoiaDB(tmp_path, config=cfg_onnx, enable_vec=True) as db:
        assert db.get_meta("vec_pending:feature") is None
        all_nodes = db.struct_conn.execute("SELECT COUNT(*) FROM code_nodes").fetchone()[0]
        assert db.struct_conn.execute("SELECT COUNT(*) FROM vec_keys").fetchone()[0] == all_nodes
