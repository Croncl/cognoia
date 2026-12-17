"""Standard mode with no embedding backend installed: say so, and fill the vectors once one is."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia import cli
from cognoia.agents.onboarding import checklist
from cognoia.ast_engine import indexer
from cognoia.ast_engine.indexer import index_repository
from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.memory_engine import embeddings
from cognoia.storage.db import CognoiaDB
from tests.test_hybrid_retrieval import FakeMultiRepEmbedder

runner = CliRunner()


def _repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text(
        "def compute(x):\n    return x * 2\n\n\ndef twice(y):\n    return y + y\n"
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])


def _text(steps) -> str:
    return " ".join(s.text for s in steps)


def test_checklist_flags_standard_mode_without_a_backend(tmp_path: Path) -> None:
    base = {"agents": [], "git_hooks": None, "nodes": 10, "unverified": 0}
    missing = checklist(tmp_path, vec_enabled=True, vec_backend=None, **base)
    flagged = [s for s in missing if "no embedding backend is installed" in s.text]
    assert len(flagged) == 1 and not flagged[0].done
    assert "[mcp,viewer,onnx]" in flagged[0].text and "cognoia index" in flagged[0].text

    ok = checklist(tmp_path, vec_enabled=True, vec_backend="onnx", **base)
    assert "Semantic search on: BGE-M3 through onnx." in _text(ok)
    assert "no embedding backend" not in _text(ok)


def test_light_mode_hint_includes_the_install_only_when_needed(tmp_path: Path) -> None:
    base = {"agents": [], "git_hooks": None, "nodes": 10, "unverified": 0, "vec_enabled": False}
    without = _text(checklist(tmp_path, vec_backend=None, **base))
    assert "[mcp,viewer,onnx]" in without and "cognoia init --mode standard" in without
    installed = _text(checklist(tmp_path, vec_backend="flagembedding", **base))
    assert "[mcp,viewer,onnx]" not in installed and "cognoia init --mode standard" in installed


def test_index_warns_when_no_backend_is_installed(tmp_path: Path, monkeypatch) -> None:
    _repo(tmp_path)
    save_config(tmp_path, CognoiaConfig(embedding_dim=8))
    monkeypatch.setattr(embeddings, "resolve_backend", lambda cfg: None)
    monkeypatch.setattr(cli, "resolve_backend", lambda cfg: None)

    res = runner.invoke(app, ["index", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    out = " ".join(res.output.split())
    assert "No vectors:" in out and "[mcp,viewer,onnx]" in out

    quiet = runner.invoke(app, ["index", "--no-vec", "--path", str(tmp_path)])
    assert "No vectors:" not in quiet.output


def test_vectors_are_filled_by_a_plain_index_after_installing_a_backend(
    tmp_path: Path, monkeypatch
) -> None:
    """The hint promises that `cognoia index` (not --full) encodes what was left out."""
    _repo(tmp_path)
    cfg = CognoiaConfig(embedding_dim=8)
    monkeypatch.setattr(indexer, "get_embedder", lambda c: None)
    first = index_repository(tmp_path, full=True, enable_vec=True, cfg=cfg)
    with CognoiaDB(tmp_path, config=cfg, enable_vec=True) as db:
        assert db.count_code_vectors(first.branch)[0] == 0

    monkeypatch.setattr(indexer, "get_embedder", lambda c: FakeMultiRepEmbedder(dim=8))
    second = index_repository(tmp_path, enable_vec=True, cfg=cfg)
    assert second.files_indexed == 0  # nothing changed on disk
    with CognoiaDB(tmp_path, config=cfg, enable_vec=True) as db:
        with_vec, total = db.count_code_vectors(second.branch)
    assert total > 0 and with_vec == total


def test_init_output_shows_the_install_command(tmp_path: Path, monkeypatch) -> None:
    """Rich must not swallow `[mcp,viewer,onnx]` as markup in the printed checklist."""
    _repo(tmp_path)
    monkeypatch.setattr(embeddings, "resolve_backend", lambda cfg: None)
    monkeypatch.setattr(cli, "resolve_backend", lambda cfg: None)
    res = runner.invoke(
        app, ["init", "--agent", "none", "--no-git-hooks", "--dim", "8", "--path", str(tmp_path)]
    )
    assert res.exit_code == 0, res.output
    out = " ".join(res.output.split())
    assert "no embedding backend is installed" in out
    assert (
        '"cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia"' in out
        and "or [vec]:" in out
    )
