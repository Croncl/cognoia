"""Shared test fixtures."""

from __future__ import annotations

import pytest

# Modules that import `get_embedder` by name and would otherwise load the real
# BGE-M3 model (~2.2 GB download) whenever the `vec` extra is installed.
_GET_EMBEDDER_SITES = (
    "syngraph.memory_engine.embeddings",
    "syngraph.ast_engine.indexer",
    "syngraph.agents.mcp_server",
    "syngraph.agents.claude_hooks",
    "syngraph.cli",
)


@pytest.fixture(autouse=True)
def _no_real_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests hermetic: never load BGE-M3; tests needing vectors pass a fake embedder."""
    for module in _GET_EMBEDDER_SITES:
        monkeypatch.setattr(f"{module}.get_embedder", lambda *_a, **_k: None)
