"""vec_dense rows are reached by rowid through vec_dense_ids (ADR-069)."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from cognoia.config import CognoiaConfig
from cognoia.storage.db import CognoiaDB

CFG = CognoiaConfig(mode="standard", embedding_dim=8, use_vec=True)


def _vec(x: float) -> list[float]:
    return [x] * 8


def _open(root: Path) -> CognoiaDB:
    db = CognoiaDB(root, config=CFG, enable_vec=True)
    if not db.vec_loaded:
        db.close()
        pytest.skip("sqlite-vec not available")
    return db


def _dense(db: CognoiaDB) -> list[tuple[int, str]]:
    return sorted(tuple(r) for r in db.struct_conn.execute("SELECT rowid, entity_id FROM vec_dense"))


def _mapped(db: CognoiaDB) -> list[tuple[int, str]]:
    return sorted(tuple(r) for r in db.struct_conn.execute("SELECT rid, entity_id FROM vec_dense_ids"))


def test_upsert_copy_and_delete_keep_one_mapped_row_per_entity(tmp_path: Path) -> None:
    with _open(tmp_path) as db:
        db.upsert_code_dense("a", _vec(1.0))
        db.upsert_code_dense("b", _vec(2.0))
        db.upsert_code_dense("a", _vec(3.0))
        db.upsert_sparse_vector("a", "code", {"x": 1.0})
        assert db.copy_code_vectors("a", "c", 8)
        assert db.has_code_vectors("c", 8)
        assert db.dense_get("code", "a") == struct.pack("8f", *_vec(3.0))
        assert sorted(e for _, e in _dense(db)) == ["a", "b", "c"]
        assert _dense(db) == _mapped(db)

        db.dense_delete("code", ["a", "missing"])
        assert sorted(e for _, e in _dense(db)) == ["b", "c"]
        assert _dense(db) == _mapped(db)

        db.prune_orphan_code_vectors()  # none of them is a code node
        assert _dense(db) == [] == _mapped(db)


def test_rows_written_without_the_map_are_mapped_on_open(tmp_path: Path) -> None:
    """A version before ADR-069 inserts into vec_dense only; opening the DB maps those rows."""
    with _open(tmp_path) as db:
        db.upsert_code_dense("a", _vec(1.0))
        db.struct_conn.execute(
            "INSERT INTO vec_dense(entity_id, entity_type, embedding) VALUES ('old', 'code', ?)",
            (struct.pack("8f", *_vec(2.0)),),
        )
        db.commit_structure()

    with _open(tmp_path) as db:
        assert "old" in [e for _, e in _mapped(db)]
        assert db.has_code_vectors("old", 8) is False  # no sparse vector, but the dense one is found
        assert db.dense_get("code", "old") is not None
        db.upsert_code_dense("old", _vec(4.0))
        assert sorted(e for _, e in _dense(db)) == ["a", "old"]
        assert _dense(db) == _mapped(db)


def test_a_reused_rowid_is_not_deleted_for_another_entity(tmp_path: Path) -> None:
    """A stale map entry whose rowid now holds another entity leaves that row alone and is
    pointed at its real owner."""
    with _open(tmp_path) as db:
        db.upsert_code_dense("a", _vec(1.0))
        rid = db.struct_conn.execute("SELECT rid FROM vec_dense_ids").fetchone()[0]
        db.struct_conn.execute("UPDATE vec_dense_ids SET entity_id = 'ghost' WHERE rid = ?", (rid,))
        assert db.dense_get("code", "ghost") is None
        db.dense_delete("code", ["ghost"])
        assert [e for _, e in _dense(db)] == ["a"]
        assert _mapped(db) == [(rid, "a")]


def test_a_dimension_change_clears_the_map(tmp_path: Path) -> None:
    with _open(tmp_path) as db:
        db.upsert_code_dense("a", _vec(1.0))
        db.commit_structure()
    cfg16 = CognoiaConfig(mode="standard", embedding_dim=16, use_vec=True)
    with CognoiaDB(tmp_path, config=cfg16, enable_vec=True) as db:
        assert _dense(db) == [] == _mapped(db)
