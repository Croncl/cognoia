"""Shared test fixtures."""

from __future__ import annotations

import pytest

# Modules that import `get_embedder` by name and would otherwise load the real
# BGE-M3 model (~2.2 GB download) whenever the `vec` extra is installed.
_GET_EMBEDDER_SITES = (
    "cognoia.memory_engine.embeddings",
    "cognoia.ast_engine.indexer",
    "cognoia.agents.mcp_server",
    "cognoia.agents.claude_hooks",
    "cognoia.cli",
)


@pytest.fixture(autouse=True)
def _no_real_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests hermetic: never load BGE-M3; tests needing vectors pass a fake embedder."""
    for module in _GET_EMBEDDER_SITES:
        monkeypatch.setattr(f"{module}.get_embedder", lambda *_a, **_k: None, raising=False)


@pytest.fixture(autouse=True)
def _no_git_hooks_from_init(monkeypatch: pytest.MonkeyPatch) -> None:
    """`cognoia init` installs Git hooks that would spawn the real `cognoia` in temp repos."""
    monkeypatch.setattr("cognoia.cli._install_git_hooks_quietly", lambda _root: None)


@pytest.fixture(autouse=True)
def _no_real_antigravity_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """`setup antigravity` writes a global file under ~/.gemini; keep tests away from it."""
    path = tmp_path_factory.mktemp("antigravity") / "mcp_config.json"
    monkeypatch.setenv("COGNOIA_ANTIGRAVITY_MCP_CONFIG", str(path))
