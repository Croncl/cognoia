"""search_fts rows are reached by rowid through search_fts_ids (ADR-068)."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def _fts_rows(db: CognoiaDB) -> list[tuple[str, str]]:
    return sorted(tuple(r) for r in db.struct_conn.execute("SELECT entity_type, entity_id FROM search_fts"))


def _mapped(db: CognoiaDB) -> list[tuple[str, str]]:
    return sorted(tuple(r) for r in db.struct_conn.execute("SELECT entity_type, entity_id FROM search_fts_ids"))


def test_reindex_and_memories_keep_one_fts_row_per_entity(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def f():\n    return 1\n\ndef g():\n    return f()\n", encoding="utf-8")
    index_repository(tmp_path, full=True, enable_vec=False)
    (tmp_path / "a.py").write_text("def f():\n    return 2\n\ndef h():\n    return f()\n", encoding="utf-8")
    index_repository(tmp_path, enable_vec=False)

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        m1 = db.create_memory(kind="decision", title="Cache", body="v1", branch="local")
        m2 = db.create_memory(kind="decision", title="Cache", body="v2", branch="local", supersedes_id=m1)
        db.replace_memory_text(m2, "Cache", "redacted")
        db.commit_structure()
        nodes = {r[0] for r in db.struct_conn.execute("SELECT id FROM code_nodes")}
        rows = _fts_rows(db)
        assert rows == _mapped(db)
        assert rows == sorted([("code", n) for n in nodes] + [("memory", m2)])
        body = db.struct_conn.execute("SELECT content FROM search_fts WHERE entity_id = ?", (m2,)).fetchone()[0]
        assert body == "redacted"


def test_rows_written_without_the_map_are_mapped_on_open(tmp_path: Path) -> None:
    """A version before ADR-068 inserts into search_fts only; opening the DB maps those rows,
    so the next delete still finds them. (A code row: an orphan memory row would be dropped
    on open by sync_memory_search, ADR-072.)"""
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    index_repository(tmp_path, full=True, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.struct_conn.execute(
            "INSERT INTO search_fts(entity_type, entity_id, title, content) VALUES ('code', 'old', 't', 'b')"
        )
        db.commit_structure()

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert ("code", "old") in _mapped(db)
        db.fts_delete("code", ["old"])
        assert ("code", "old") not in _fts_rows(db)
        assert _fts_rows(db) == _mapped(db)


def test_a_reused_rowid_is_not_deleted_for_another_entity(tmp_path: Path) -> None:
    """A stale map entry whose rowid now holds another entity leaves that row alone."""
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    index_repository(tmp_path, full=True, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.fts_insert("memory", "gone", "t", "b")
        rid = db.struct_conn.execute("SELECT rid FROM search_fts_ids WHERE entity_id = 'gone'").fetchone()[0]
        # what a version without the map does: drops the row and writes another at the same rowid
        db.struct_conn.execute("DELETE FROM search_fts WHERE rowid = ?", (rid,))
        db.struct_conn.execute(
            "INSERT INTO search_fts(rowid, entity_type, entity_id, title, content) VALUES (?, 'memory', 'kept', 't', 'b')",
            (rid,),
        )
        db.fts_delete("memory", ["gone"])
        assert ("memory", "kept") in _fts_rows(db)


def test_connections_use_a_page_cache_sized_for_large_indexes(tmp_path: Path) -> None:
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        for conn in (db.struct_conn, db.mem_conn):
            assert conn.execute("PRAGMA cache_size").fetchone()[0] == -65536


def test_deleting_a_files_nodes_uses_an_index(tmp_path: Path) -> None:
    # replace_file_nodes and the files(id) cascade look nodes up by file_id alone; with only the
    # (branch, file_id) index each file scanned the whole table, quadratic on a kernel.
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        plan = " ".join(
            str(row[-1])
            for row in db.struct_conn.execute(
                "EXPLAIN QUERY PLAN DELETE FROM code_nodes WHERE file_id = 1"
            )
        )
        assert "SEARCH code_nodes USING COVERING INDEX idx_nodes_file" in plan
        assert "SCAN" not in plan


def test_open_syncs_memory_rows_with_memory_db(tmp_path: Path) -> None:
    """memory.db may change under this checkout (another worktree, a team pull): opening adds
    the missing memory rows and drops the orphans (ADR-072)."""
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    index_repository(tmp_path, full=True, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        mid = db.create_memory(kind="decision", title="Retry policy", body="b", branch="local")
        db.commit_structure()
        db.fts_delete("memory", [mid])  # as if written by another checkout
        db.fts_insert("memory", "orphan", "t", "b")
        db.commit_structure()

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        mapped = _mapped(db)
        assert ("memory", mid) in mapped
        assert ("memory", "orphan") not in mapped
        assert _fts_rows(db) == mapped
