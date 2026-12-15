"""An index run killed midway must leave nothing half done for good (ADR-053)."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.ast_engine import indexer
from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


class DyingEmbedder(FakeMultiRepEmbedder):
    """Stands in for Ctrl+C / OOM while embedding a large repository."""

    def encode_code(self, texts):  # type: ignore[no-untyped-def]
        raise KeyboardInterrupt


def _edges(root: Path) -> int:
    with CognoiaDB(root, config=CFG, enable_vec=False) as db:
        return len(db.get_all_edges("main"))


def _repo(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import helper\n\ndef run():\n    return helper()\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])


def _code_vectors(root: Path) -> int:
    with CognoiaDB(root, config=CFG, enable_vec=True) as db:
        return db.struct_conn.execute("SELECT COUNT(*) FROM vec_sparse WHERE entity_type = 'code'").fetchone()[0]


def test_graph_is_complete_when_vectors_are_interrupted_and_next_run_finishes_them(tmp_path: Path) -> None:
    # ADR-053: the graph comes first; dying while embedding leaves it whole and usable
    _repo(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=DyingEmbedder(dim=8))
    assert _edges(tmp_path) > 0
    assert _code_vectors(tmp_path) == 0

    # No file changed since, yet the pending vectors are computed on the next run.
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=FakeMultiRepEmbedder(dim=8))
    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        nodes = db.struct_conn.execute("SELECT COUNT(*) FROM code_nodes WHERE branch = 'main'").fetchone()[0]
        assert db.get_meta("vec_pending:main") is None
    assert _code_vectors(tmp_path) == nodes


def test_rerun_after_index_dies_before_edges_rebuilds_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path)

    def die(*_a, **_k):  # stands in for Ctrl+C / OOM right after the nodes are committed
        raise KeyboardInterrupt

    monkeypatch.setattr(indexer, "resolve_raw_edges", die)
    with pytest.raises(KeyboardInterrupt):
        index_repository(tmp_path, enable_vec=False, cfg=CFG)
    assert _edges(tmp_path) == 0
    monkeypatch.undo()

    # The next run sees unchanged file hashes; it must still redo the unfinished work.
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    assert _edges(tmp_path) > 0
