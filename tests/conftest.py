"""Shared test fixtures."""

from __future__ import annotations

import pytest

# Modules that import `get_embedder` by name and would otherwise load the real
# BGE-M3 model (~2.2 GB download) whenever the `vec` extra is installed. A module that
# moves or drops the import must be updated here: the fixture raises instead of silently
# letting tests load the model (a stale entry once made the suite 35x slower).
_GET_EMBEDDER_SITES = (
    "cognoia.memory_engine.embeddings",
    "cognoia.ast_engine.indexer",
    "cognoia.agents.tool_service",
    "cognoia.cli.explore",
    "cognoia.cli.memory",
    "cognoia.cli.evaluation",
)


@pytest.fixture(autouse=True)
def _no_real_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests hermetic: never load BGE-M3; tests needing vectors pass a fake embedder."""
    for module in _GET_EMBEDDER_SITES:
        monkeypatch.setattr(f"{module}.get_embedder", lambda *_a, **_k: None)


@pytest.fixture(autouse=True)
def _no_git_hooks_from_init(monkeypatch: pytest.MonkeyPatch) -> None:
    """`cognoia init` installs Git hooks that would spawn the real `cognoia` in temp repos."""
    monkeypatch.setattr("cognoia.cli.project._install_git_hooks_quietly", lambda _root: None)


@pytest.fixture(autouse=True)
def _no_real_antigravity_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """`setup antigravity` writes a global file under ~/.gemini; keep tests away from it."""
    path = tmp_path_factory.mktemp("antigravity") / "mcp_config.json"
    monkeypatch.setenv("COGNOIA_ANTIGRAVITY_MCP_CONFIG", str(path))


@pytest.fixture(autouse=True)
def _no_real_cline_config(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """`setup cline` writes Cline's global MCP file under ~/.cline; keep tests away from it."""
    path = tmp_path_factory.mktemp("cline") / "settings" / "cline_mcp_settings.json"
    monkeypatch.setenv("COGNOIA_CLINE_MCP_CONFIG", str(path))


@pytest.fixture(autouse=True)
def _no_real_quest_locks(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Runner slots (ADR-084) are machine-wide files; keep tests off the real ones."""
    monkeypatch.setenv("COGNOIA_LOCKS_DIR", str(tmp_path_factory.mktemp("locks")))


@pytest.fixture(autouse=True)
def _no_real_project_registry(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """`cognoia init` registers projects for `cognoia upgrade` (ADR-085) in a machine-wide file."""
    monkeypatch.setenv("COGNOIA_PROJECTS_FILE", str(tmp_path_factory.mktemp("registry") / "projects.json"))


@pytest.fixture(autouse=True)
def _no_real_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The user config (ADR-087) would add this machine's runners and agents to every test project."""
    monkeypatch.setenv("COGNOIA_USER_CONFIG", str(tmp_path_factory.mktemp("userconf") / "config.toml"))
