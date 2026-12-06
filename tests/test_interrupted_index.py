"""An index run killed after nodes are committed must not leave a graph without edges."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest
from test_hybrid_retrieval import FakeMultiRepEmbedder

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


def test_rerun_after_interrupted_index_rebuilds_edges(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    (tmp_path / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import helper\n\ndef run():\n    return helper()\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    repo.create_commit("HEAD", SIG, SIG, "base", idx.write_tree(), [])

    with pytest.raises(KeyboardInterrupt):
        index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=DyingEmbedder(dim=8))
    assert _edges(tmp_path) == 0  # nodes were committed, edges never written

    # The next run sees unchanged file hashes; it must still redo the unfinished work.
    index_repository(tmp_path, enable_vec=False, cfg=CFG)
    assert _edges(tmp_path) > 0
