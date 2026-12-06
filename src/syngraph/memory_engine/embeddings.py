"""Local multi-representation embeddings (BGE-M3) with automatic device detection."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from syngraph.config import SynGraphConfig


@dataclass
class EncodedBatch:
    dense: list[list[float]]
    sparse: list[dict[str, float]]


@runtime_checkable
class EmbedderProtocol(Protocol):
    """Interface implemented by local BGE-M3 and deterministic test embedders."""

    dim: int

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        """Encode code snippets with both dense and sparse representations."""
        ...

    def encode_memories(self, texts: list[str]) -> list[list[float]]:
        """Encode narrative memories with dense embeddings only."""
        ...

    def encode_query(
        self,
        query: str,
        *,
        include_dense: bool = True,
        include_sparse: bool = True,
    ) -> tuple[list[float] | None, dict[str, float]]:
        """Encode a single search query."""
        ...

    def rerank_colbert(self, query: str, documents: list[str]) -> list[float]:
        """Compute ColBERT late-interaction relevance scores for `(query, doc)` pairs."""
        ...


def detect_device() -> tuple[str, bool]:
    """Detect best available accelerator: CUDA -> MPS -> CPU.

    Returns:
        `(device, use_fp16)`
    """
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return ("cuda", True)
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return ("mps", True)
    except ImportError:
        pass
    return ("cpu", False)


def _truncate_and_normalize(vec: list[float], target_dim: int) -> list[float]:
    sliced = vec[:target_dim] if len(vec) > target_dim else vec
    norm = math.sqrt(sum(v * v for v in sliced))
    if norm > 0.0:
        return [float(v / norm) for v in sliced]
    return [float(v) for v in sliced]


class BGEM3Embedder:
    """Lazy-loaded `BAAI/bge-m3` wrapper via `FlagEmbedding`."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        dim: int = 1024,
        max_length: int = 8192,
    ) -> None:
        self.model_name = model_name
        self.dim = dim
        self.max_length = max_length
        self._model = None

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        try:
            from FlagEmbedding import BGEM3FlagModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "FlagEmbedding is not installed. Install with `uv sync --extra vec` "
                "or run SynGraph in light mode (`--no-vec`)."
            ) from exc

        device, use_fp16 = detect_device()
        self._model = BGEM3FlagModel(
            self.model_name,
            use_fp16=use_fp16,
            device=device,
        )
        return self._model

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        if not texts:
            return EncodedBatch(dense=[], sparse=[])
        model = self._ensure_model()
        out = model.encode(
            texts,
            max_length=self.max_length,
            return_dense=True,
            return_sparse=True,
            return_colbert_vecs=False,
        )
        dense = [_truncate_and_normalize(list(v), self.dim) for v in out["dense_vecs"]]
        sparse = [
            {str(k): float(w) for k, w in weights.items() if float(w) > 0.0}
            for weights in out["lexical_weights"]
        ]
        return EncodedBatch(dense=dense, sparse=sparse)

    def encode_memories(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._ensure_model()
        out = model.encode(
            texts,
            max_length=self.max_length,
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
        )
        return [_truncate_and_normalize(list(v), self.dim) for v in out["dense_vecs"]]

    def encode_query(
        self,
        query: str,
        *,
        include_dense: bool = True,
        include_sparse: bool = True,
    ) -> tuple[list[float] | None, dict[str, float]]:
        model = self._ensure_model()
        out = model.encode(
            [query],
            max_length=self.max_length,
            return_dense=include_dense,
            return_sparse=include_sparse,
            return_colbert_vecs=False,
        )
        dense_vec = (
            _truncate_and_normalize(list(out["dense_vecs"][0]), self.dim)
            if include_dense
            else None
        )
        sparse_vec = (
            {str(k): float(w) for k, w in out["lexical_weights"][0].items() if float(w) > 0.0}
            if include_sparse
            else {}
        )
        return (dense_vec, sparse_vec)

    def rerank_colbert(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        model = self._ensure_model()
        pairs = [(query, doc) for doc in documents]
        scores = model.compute_score(
            pairs,
            weights_for_different_modes=[0.0, 0.0, 1.0],
        )
        colbert_scores = scores.get("colbert", []) if isinstance(scores, dict) else scores
        return [float(s) for s in colbert_scores]


def get_embedder(cfg: SynGraphConfig, *, require_vec: bool = False) -> BGEM3Embedder | None:
    """Return a `BGEM3Embedder` if vector mode is enabled and `FlagEmbedding` is installed."""
    if not cfg.vec_enabled:
        return None
    try:
        import FlagEmbedding  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        if require_vec:
            raise RuntimeError(
                "BGE-M3 backend requires `FlagEmbedding` (`syngraph[vec]`). "
                "Use `--no-vec` for FTS5-only mode."
            ) from None
        return None
    return BGEM3Embedder(model_name=cfg.embedding_model, dim=cfg.embedding_dim)
