"""Hybrid memory retrieval, local BGE-M3 embeddings, and memory lifecycle management."""

from syngraph.memory_engine.embeddings import BGEM3Embedder, EmbedderProtocol, get_embedder
from syngraph.memory_engine.lifecycle import (
    archive_memory,
    get_history,
    revalidate_memory,
    store_memory,
    supersede_memory,
)
from syngraph.memory_engine.retriever import HybridRetriever, RetrievalResult, SearchHit

__all__ = [
    "BGEM3Embedder",
    "EmbedderProtocol",
    "HybridRetriever",
    "RetrievalResult",
    "SearchHit",
    "archive_memory",
    "get_embedder",
    "get_history",
    "revalidate_memory",
    "store_memory",
    "supersede_memory",
]
