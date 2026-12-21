"""Local multi-representation embeddings (BGE-M3) with automatic device detection."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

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
    """Per text: a normalized dense vector (truncated to `dim`) and sparse lexical weights."""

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
        self.vector_id: str | None = None  # set by get_embedder (ADR-067)
        self.legacy_vector_id: str | None = None
        self.max_length = max_length
        self.code_max_length = code_max_length
        self.batch_size = batch_size
        self._model = None

    def _ensure_model(self) -> Any:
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
        """Encode code snippets into normalized dense vectors and sparse lexical weights."""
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
        """Encode narrative memories into normalized dense vectors only."""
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
        """Encode one query; dense is None and sparse empty when the matching flag is off."""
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
        """ColBERT late-interaction score per document, in input order."""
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


ONNX_MODEL = "gpahal/bge-m3-onnx-int8"
ONNX_FILES = ("model_quantized.onnx", "tokenizer.json")


def _embed_threads() -> int:
    """Same policy as `_limit_cpu_threads`: half the usable CPUs unless overridden."""
    env_threads = os.environ.get("COGNOIA_EMBED_THREADS", "").strip()
    if env_threads.isdigit() and int(env_threads) > 0:
        return int(env_threads)
    omp = os.environ.get("OMP_NUM_THREADS", "").strip()
    if omp.isdigit() and int(omp) > 0:
        return int(omp)
    return max(1, _usable_cpus() // 2)


class _TokenizerAdapter:
    """One interface over both `tokenizers` APIs: 0.x encodes on `Tokenizer`, 1.x moved encoding to
    `Tokenizer.compile()` and takes padding/truncation per call. Without padding either way: the
    embedder pads each batch by hand to its own longest text (ADR-078)."""

    def __init__(self, path: str) -> None:
        import tokenizers  # type: ignore[import-not-found]

        tok = tokenizers.Tokenizer.from_file(path)
        self._truncation = getattr(tokenizers, "Truncation", None)
        self._legacy = hasattr(tok, "encode_batch")
        if self._legacy:
            tok.no_padding()
        else:
            tok = tok.compile()
        self._tok = tok

    def token_to_id(self, token: str) -> int | None:
        """Vocabulary id of `token`, or None when the tokenizer does not know it."""
        return self._tok.token_to_id(token)

    def encode_ids(self, texts: list[str], max_length: int) -> list[list[int]]:
        """Token ids per text, truncated to `max_length`; no padding (the caller pads per batch)."""
        if self._legacy:
            self._tok.enable_truncation(max_length=max_length)
            encodings = self._tok.encode_batch(texts)
        else:
            encodings = self._tok.encode_batch(
                texts, padding=None, truncation=self._truncation(max_length=max_length)
            )
        return [list(e.ids) for e in encodings]


class OnnxBGEM3Embedder:
    """BGE-M3 quantized to int8, run by ONNX Runtime on CPU: no torch, about 0.6 GB on disk.

    The exported graph returns the dense, sparse and ColBERT outputs of the same three heads
    FlagEmbedding uses; the post-processing below mirrors FlagEmbedding's (ADR-067).
    """

    def __init__(
        self,
        model_name: str = ONNX_MODEL,
        dim: int = 1024,
        max_length: int = TEXT_MAX_LENGTH,
        code_max_length: int = CODE_MAX_LENGTH,
        batch_size: int | None = None,
    ) -> None:
        self.model_name = model_name
        self.dim = dim
        self.vector_id: str | None = None  # set by get_embedder (ADR-067)
        self.legacy_vector_id: str | None = None
        self.max_length = max_length
        self.code_max_length = code_max_length
        # On CPU one text per run is fastest: no padding work (measured in ADR-067)
        self.batch_size = batch_size
        self._session = None
        self._tokenizer = None
        self._skip_ids: set[int] = set()
        self._pad_id = 1

    def _ensure_model(self) -> Any:
        if self._session is not None:
            return self._session
        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
            import tokenizers  # type: ignore[import-not-found]  # noqa: F401
            from huggingface_hub import hf_hub_download  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "The ONNX backend needs `onnxruntime`, `tokenizers` and `huggingface_hub`. "
                "Install with `uv sync --extra onnx` or run Cognoia in light mode (`--no-vec`)."
            ) from exc
        paths = {name: hf_hub_download(self.model_name, name) for name in ONNX_FILES}
        tok = _TokenizerAdapter(paths["tokenizer.json"])
        pad = tok.token_to_id("<pad>")
        self._pad_id = pad if pad is not None else 1
        self._skip_ids = {i for t in ("<s>", "</s>", "<pad>", "<unk>") if (i := tok.token_to_id(t)) is not None}
        self._tokenizer = tok
        if self.batch_size is None:
            env_batch = os.environ.get("COGNOIA_EMBED_BATCH", "").strip()
            self.batch_size = int(env_batch) if env_batch.isdigit() and int(env_batch) > 0 else 1
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = _embed_threads()
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            paths["model_quantized.onnx"], sess_options=opts, providers=["CPUExecutionProvider"]
        )
        return self._session

    def _run(self, texts: list[str], max_length: int) -> list[tuple[list[float], dict[str, float], object]]:
        """(dense, sparse, colbert) per text, in input order. Longest first, like FlagEmbedding,
        so each batch pads to similar lengths."""
        import numpy as np  # type: ignore[import-not-found]

        session = self._ensure_model()
        tok = self._tokenizer
        assert tok is not None and self.batch_size is not None
        encodings = tok.encode_ids(texts, max_length)
        order = sorted(range(len(texts)), key=lambda i: -len(encodings[i]))
        out: list[tuple[list[float], dict[str, float], object] | None] = [None] * len(texts)
        for start in range(0, len(order), self.batch_size):
            idx = order[start : start + self.batch_size]
            width = max(len(encodings[i]) for i in idx)
            ids = np.full((len(idx), width), self._pad_id, dtype=np.int64)
            mask = np.zeros((len(idx), width), dtype=np.int64)
            for row, i in enumerate(idx):
                n = len(encodings[i])
                ids[row, :n] = encodings[i]
                mask[row, :n] = 1
            dense, sparse, colbert = session.run(None, {"input_ids": ids, "attention_mask": mask})
            for row, i in enumerate(idx):
                n = int(mask[row].sum())
                weights: dict[str, float] = {}
                for tid, w in zip(ids[row, :n].tolist(), sparse[row, :n, 0].tolist(), strict=True):
                    if w > 0.0 and tid not in self._skip_ids and w > weights.get(str(tid), 0.0):
                        weights[str(tid)] = float(w)
                out[i] = (
                    _truncate_and_normalize(dense[row].tolist(), self.dim),
                    weights,
                    colbert[row, : max(n - 1, 0)],
                )
        return [o for o in out if o is not None]

    def encode_code(self, texts: list[str]) -> EncodedBatch:
        """Encode code snippets into normalized dense vectors and sparse lexical weights."""
        if not texts:
            return EncodedBatch(dense=[], sparse=[])
        rows = self._run(texts, self.code_max_length)
        return EncodedBatch(dense=[r[0] for r in rows], sparse=[r[1] for r in rows])

    def encode_memories(self, texts: list[str]) -> list[list[float]]:
        """Encode narrative memories into normalized dense vectors only."""
        if not texts:
            return []
        return [r[0] for r in self._run(texts, self.max_length)]

    def encode_query(
        self,
        query: str,
        *,
        include_dense: bool = True,
        include_sparse: bool = True,
    ) -> tuple[list[float] | None, dict[str, float]]:
        """Encode one query; dense is None and sparse empty when the matching flag is off."""
        dense, sparse, _ = self._run([query], self.max_length)[0]
        return (dense if include_dense else None, sparse if include_sparse else {})

    def rerank_colbert(self, query: str, documents: list[str]) -> list[float]:
        """ColBERT late-interaction score per document, in input order."""
        if not documents:
            return []
        rows = self._run([query, *documents], self.max_length)
        q = rows[0][2]
        scores = []
        for _, _, p in rows[1:]:
            sims = q @ p.T  # type: ignore[operator]
            scores.append(float(sims.max(axis=1).sum() / max(len(q), 1)) if sims.size else 0.0)
        return scores


BACKENDS = ("auto", "flagembedding", "onnx")


def _installed(module: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def resolve_backend(cfg: CognoiaConfig) -> str | None:
    """The backend that will actually run: "flagembedding", "onnx", or None when neither is installed.

    "auto" prefers FlagEmbedding when it is installed: ONNX int8 found 2.3 points fewer targets
    in the top 6 over four repos (ADR-067), so adding onnxruntime next to torch must not swap
    the vectors. ONNX runs when it is the only one installed (`cognoia[onnx]`, no torch).
    An explicit choice that is not installed resolves to None, never to the other backend.
    """
    choice = (cfg.embedding_backend or "auto").strip().lower()
    onnx_ok = _installed("onnxruntime") and _installed("tokenizers") and _installed("huggingface_hub")
    if choice == "onnx":
        return "onnx" if onnx_ok else None
    if choice == "flagembedding":
        return "flagembedding" if _installed("FlagEmbedding") else None
    if _installed("FlagEmbedding"):
        return "flagembedding"
    return "onnx" if onnx_ok else None


def vector_model_id(cfg: CognoiaConfig) -> str:
    """Identity of the vectors this config produces; FlagEmbedding keeps the pre-ADR-067 form."""
    backend = resolve_backend(cfg) or "flagembedding"
    base = f"{cfg.embedding_model}\0{cfg.embedding_dim}"
    return base if backend == "flagembedding" else f"{backend}:{ONNX_MODEL}\0{base}"


def get_embedder(
    cfg: CognoiaConfig, *, require_vec: bool = False
) -> BGEM3Embedder | OnnxBGEM3Embedder | None:
    """The configured BGE-M3 backend if vector mode is on and it is installed (ADR-067)."""
    if not cfg.vec_enabled:
        return None
    backend = resolve_backend(cfg)
    emb: BGEM3Embedder | OnnxBGEM3Embedder | None = None
    if backend == "onnx":
        emb = OnnxBGEM3Embedder(dim=cfg.embedding_dim)
    elif backend == "flagembedding":
        emb = BGEM3Embedder(model_name=cfg.embedding_model, dim=cfg.embedding_dim)
    if emb is not None:
        # the search compares these with the `vec_model` meta of the database it reads
        emb.vector_id = vector_model_id(cfg)
        emb.legacy_vector_id = f"{cfg.embedding_model}\0{cfg.embedding_dim}"
        return emb
    if require_vec:
        raise RuntimeError(
            f"No embedding backend installed for embedding_backend='{cfg.embedding_backend}'. "
            "Install `cognoia[onnx]` (small, CPU) or `cognoia[vec]` (torch), or use `--no-vec`."
        )
    return None
