"""Local multi-representation embeddings (BGE-M3) with automatic device detection."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from cognoia.config import CognoiaConfig

# Code snippets are cut to 1500 characters before encoding (~500-700 tokens), so a longer
# window only lets padding grow; memories and queries get a larger one.
CODE_MAX_LENGTH = 1024
TEXT_MAX_LENGTH = 2048
# On CPU, activation memory grows with batch x sequence^2 and torch cannot recover from
# running out of RAM (the kernel kills the process), so batches stay small there.
# The batch also shrinks when little RAM is free at start (the editor may already hold a lot).
CPU_BATCH_SIZE = 16
CPU_BATCH_BY_FREE_RAM_GB = ((8.0, 16), (4.0, 8), (0.0, 4))
ACCELERATOR_BATCH_SIZE = 64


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


def _usable_cpus() -> int:
    """CPUs this process may actually use: affinity mask and cgroup v2 quota, not the host total."""
    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    try:
        with open("/sys/fs/cgroup/cpu.max", encoding="ascii") as fh:
            quota, period = fh.read().split()[:2]
        if quota != "max" and int(period) > 0:
            cpus = min(cpus, max(1, int(quota) // int(period)))
    except (OSError, ValueError):
        pass
    return max(1, cpus)


def _available_ram_gb() -> float | None:
    """RAM the kernel can hand out right now (`MemAvailable`); `None` where it cannot be read."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / (1024 * 1024)
    except (OSError, ValueError, IndexError):
        pass
    return None


def _cpu_batch_size() -> int:
    free = _available_ram_gb()
    if free is None:
        return CPU_BATCH_SIZE
    return next(size for min_gb, size in CPU_BATCH_BY_FREE_RAM_GB if free >= min_gb)


def _limit_cpu_threads() -> None:
    """Use half of the usable CPUs so indexing does not freeze the editor running it.

    `COGNOIA_EMBED_THREADS` overrides; an explicit `OMP_NUM_THREADS` is respected.
    """
    try:
        import torch  # type: ignore[import-not-found]
    except ImportError:
        return
    env_threads = os.environ.get("COGNOIA_EMBED_THREADS", "").strip()
    if env_threads.isdigit() and int(env_threads) > 0:
        torch.set_num_threads(int(env_threads))
    elif "OMP_NUM_THREADS" not in os.environ:
        torch.set_num_threads(max(1, _usable_cpus() // 2))


class BGEM3Embedder:
    """Lazy-loaded `BAAI/bge-m3` wrapper via `FlagEmbedding`."""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        dim: int = 1024,
        max_length: int = TEXT_MAX_LENGTH,
        code_max_length: int = CODE_MAX_LENGTH,
        batch_size: int | None = None,
    ) -> None:
        self.model_name = model_name
        self.dim = dim
        self.max_length = max_length
        self.code_max_length = code_max_length
        self.batch_size = batch_size
        self._model = None

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        try:
            from FlagEmbedding import BGEM3FlagModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "FlagEmbedding is not installed. Install with `uv sync --extra vec` "
                "or run Cognoia in light mode (`--no-vec`)."
            ) from exc

        device, use_fp16 = detect_device()
        if self.batch_size is None:
            env_batch = os.environ.get("COGNOIA_EMBED_BATCH", "").strip()
            if env_batch.isdigit() and int(env_batch) > 0:
                self.batch_size = int(env_batch)
            else:
                self.batch_size = _cpu_batch_size() if device == "cpu" else ACCELERATOR_BATCH_SIZE
        if device == "cpu":
            _limit_cpu_threads()
        self._model = BGEM3FlagModel(
            self.model_name,
            use_fp16=use_fp16,
            devices=device,
            batch_size=self.batch_size,
        )
        return self._model

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        if not texts:
            return EncodedBatch(dense=[], sparse=[])
        model = self._ensure_model()
        out = model.encode(
            texts,
            batch_size=self.batch_size,
            max_length=self.code_max_length,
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
            batch_size=self.batch_size,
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


def get_embedder(cfg: CognoiaConfig, *, require_vec: bool = False) -> BGEM3Embedder | None:
    """Return a `BGEM3Embedder` if vector mode is enabled and `FlagEmbedding` is installed."""
    if not cfg.vec_enabled:
        return None
    try:
        import FlagEmbedding  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        if require_vec:
            raise RuntimeError(
                "BGE-M3 backend requires `FlagEmbedding` (`cognoia[vec]`). "
                "Use `--no-vec` for FTS5-only mode."
            ) from None
        return None
    return BGEM3Embedder(model_name=cfg.embedding_model, dim=cfg.embedding_dim)
