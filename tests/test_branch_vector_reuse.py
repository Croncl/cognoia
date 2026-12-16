"""First indexing of a new branch reuses embeddings of files identical to another branch."""

from __future__ import annotations

from pathlib import Path

import pygit2
from test_hybrid_retrieval import FakeMultiRepEmbedder

from cognoia.ast_engine.indexer import index_repository
from cognoia.config import CognoiaConfig, ensure_gitignore_entries, save_config
from cognoia.storage.db import CognoiaDB

SIG = pygit2.Signature("T", "t@example.com")
CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


class CountingEmbedder(FakeMultiRepEmbedder):
    def __init__(self) -> None:
        super().__init__(dim=8)
        self.encoded: list[str] = []

    def encode_code(self, texts):  # type: ignore[no-untyped-def]
        self.encoded.extend(texts)
        return super().encode_code(texts)


def _commit(repo: pygit2.Repository, msg: str) -> None:
    idx = repo.index
    idx.add_all()
    idx.write()
    parents = [] if repo.head_is_unborn else [repo.head.target]
    repo.create_commit("HEAD", SIG, SIG, msg, idx.write_tree(), parents)


def test_new_branch_only_encodes_changed_files(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    for i in range(5):
        (tmp_path / f"mod{i}.py").write_text(f"def func_{i}(token):\n    return token\n", encoding="utf-8")
    _commit(repo, "base")

    emb = CountingEmbedder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    encoded_on_main = len(emb.encoded)
    assert encoded_on_main >= 5

    repo.branches.local.create("feature", repo.head.peel(pygit2.Commit))
    repo.checkout(repo.branches.local["feature"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    (tmp_path / "mod0.py").write_text("def func_0_changed(token):\n    return token * 2\n", encoding="utf-8")
    _commit(repo, "change one file")

    emb.encoded.clear()
    summary = index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    assert summary.branch == "feature"
    assert summary.vectors_reused > 0
    assert emb.encoded and all("func_0_changed" in t or "mod0" in t for t in emb.encoded), emb.encoded

    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        conn = db.struct_conn
        feature_nodes = [r[0] for r in conn.execute("SELECT id FROM code_nodes WHERE branch = 'feature'")]
        with_dense = conn.execute(
            f"SELECT COUNT(*) FROM vec_dense WHERE entity_id IN ({','.join('?' * len(feature_nodes))})",
            feature_nodes,
        ).fetchone()[0]
        assert with_dense == len(feature_nodes)  # every node of the new branch is searchable


def _repo_with(tmp_path: Path, files: dict[str, str]) -> pygit2.Repository:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    save_config(tmp_path, CFG)
    ensure_gitignore_entries(tmp_path)
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    _commit(repo, "base")
    return repo


THREE = "def alpha(x):\n    return x + 1\n\n\ndef beta(x):\n    return x * 2\n\n\ndef gamma(x):\n    return x - 3\n"


def _vector_ids(root: Path) -> set[str]:
    with CognoiaDB(root, config=CFG, enable_vec=True) as db:
        return {r[0] for r in db.struct_conn.execute("SELECT entity_id FROM vec_sparse WHERE entity_type = 'code'")}


def test_editing_one_function_encodes_only_that_function(tmp_path: Path) -> None:
    # ADR-052: the key is the text sent to the model, so the untouched symbols of the file keep theirs
    repo = _repo_with(tmp_path, {"mod.py": THREE})
    emb = CountingEmbedder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    (tmp_path / "mod.py").write_text(THREE.replace("x * 2", "x * 20"), encoding="utf-8")
    _commit(repo, "edit beta")

    emb.encoded.clear()
    summary = index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    assert [t.split()[0] for t in emb.encoded if not t.startswith("mod")] == ["beta"], emb.encoded
    assert summary.vectors_reused >= 2


def test_moved_function_reuses_its_vectors_and_removed_ones_are_pruned(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, {"a.py": THREE, "b.py": "def other():\n    return 0\n"})
    emb = CountingEmbedder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    gamma = "def gamma(x):\n    return x - 3\n"
    (tmp_path / "a.py").write_text(THREE.replace("\n\n" + gamma, ""), encoding="utf-8")
    (tmp_path / "b.py").write_text("def other():\n    return 0\n\n\n" + gamma, encoding="utf-8")
    _commit(repo, "move gamma")

    emb.encoded.clear()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    assert not any(t.startswith("gamma") for t in emb.encoded), emb.encoded
    ids = _vector_ids(tmp_path)
    assert "main:b.py::gamma" in ids
    assert "main:a.py::gamma" not in ids  # the old symbol's vectors do not linger


def test_vectors_from_before_keys_are_adopted_once(tmp_path: Path) -> None:
    # an index built before ADR-052 has vectors and no keys: they are keyed from their text, not re-encoded
    repo = _repo_with(tmp_path, {"mod.py": THREE, "c.py": "def delta():\n    return 4\n"})
    emb = CountingEmbedder()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        db.struct_conn.execute("DELETE FROM vec_keys")
        db.commit_structure()
    (tmp_path / "c.py").write_text("def delta():\n    return 40\n", encoding="utf-8")
    _commit(repo, "edit c")

    emb.encoded.clear()
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=emb)
    assert not any(t.split()[0] in ("alpha", "beta", "gamma") for t in emb.encoded), emb.encoded
    assert any(t.startswith("delta") for t in emb.encoded)  # its file changed: unkeyed vectors are not trusted
    with CognoiaDB(tmp_path, config=CFG, enable_vec=True) as db:
        keys = db.get_vec_keys(["main:mod.py::alpha", "main:c.py::delta"])
    assert set(keys) == {"main:mod.py::alpha", "main:c.py::delta"}


class LockProbeEmbedder(FakeMultiRepEmbedder):
    """Tries a write from a second connection while encoding, as `remember` would during an index."""

    def __init__(self, root: Path) -> None:
        super().__init__(dim=8)
        self.root = root
        self.locked: list[str] = []

    def _probe(self, what: str) -> None:
        import sqlite3

        conn = sqlite3.connect(self.root / ".cognoia" / "structure.db", timeout=0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        except sqlite3.OperationalError:
            self.locked.append(what)
        finally:
            conn.close()

    def encode_code(self, texts):  # type: ignore[no-untyped-def]
        self._probe("code")
        return super().encode_code(texts)

    def encode_memories(self, texts):  # type: ignore[no-untyped-def]
        self._probe("memories")
        return super().encode_memories(texts)


def test_no_write_lock_is_held_while_encoding(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, {"a.py": THREE, "b.py": "def delta(x):\n    return x\n"})
    index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=FakeMultiRepEmbedder(dim=8))

    repo.branches.local.create("feature", repo.head.peel(pygit2.Commit))
    repo.checkout(repo.branches.local["feature"], strategy=pygit2.enums.CheckoutStrategy.FORCE)
    (tmp_path / "b.py").write_text("def delta_changed(x):\n    return x * 3\n", encoding="utf-8")
    _commit(repo, "change b")
    with CognoiaDB(tmp_path, config=CFG, enable_vec=False) as db:  # a memory with no vector yet
        db.create_memory(kind="decision", title="Note", body="Recorded without vectors.", branch="feature", scope="global")

    probe = LockProbeEmbedder(tmp_path)
    summary = index_repository(tmp_path, enable_vec=True, cfg=CFG, embedder=probe)
    assert summary.vectors_reused > 0  # the reuse phase wrote before encoding
    assert summary.memories_backfilled == 1
    assert probe.locked == []
