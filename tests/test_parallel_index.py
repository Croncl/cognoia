"""Parallel extraction (ADR-058) gives the same graph as the serial path."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.ast_engine import indexer
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def _repo(root: Path) -> None:
    for i in range(12):
        (root / f"m{i}.py").write_text(
            f"from m{(i + 1) % 12} import f{(i + 1) % 12}\n\ndef f{i}():\n    return f{(i + 1) % 12}()\n",
            encoding="utf-8",
        )
    (root / "app.ts").write_text("export const run = () => helper();\nfunction helper() { return 1; }\n", encoding="utf-8")


def _graph(root: Path) -> tuple[set[str], set[tuple[str, str, str]]]:
    with CognoiaDB(root, enable_vec=False) as db:
        nodes = {r[0] for r in db.struct_conn.execute("SELECT id FROM code_nodes")}
        edges = {tuple(r) for r in db.struct_conn.execute("SELECT src_id, dst_id, edge_type FROM code_edges")}
    return nodes, edges


def test_parallel_extraction_matches_serial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serial, parallel = tmp_path / "serial", tmp_path / "parallel"
    for d in (serial, parallel):
        d.mkdir()
        _repo(d)
    monkeypatch.setenv("COGNOIA_INDEX_WORKERS", "1")
    index_repository(serial, full=True, enable_vec=False)

    monkeypatch.setenv("COGNOIA_INDEX_WORKERS", "2")
    monkeypatch.setattr(indexer, "PARALLEL_MIN_FILES", 2)
    calls: list[int] = []
    real = indexer.ProcessPoolExecutor

    def spy(*a: object, **kw: object) -> object:
        calls.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(indexer, "ProcessPoolExecutor", spy)
    index_repository(parallel, full=True, enable_vec=False)

    assert calls, "the pool was not used"
    assert _graph(serial) == _graph(parallel)
    assert len(_graph(parallel)[0]) > 13


def test_broken_pool_falls_back_to_serial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path)
    monkeypatch.setenv("COGNOIA_INDEX_WORKERS", "2")
    monkeypatch.setattr(indexer, "PARALLEL_MIN_FILES", 2)

    def broken(*a: object, **kw: object) -> object:
        raise OSError("no processes here")

    monkeypatch.setattr(indexer, "ProcessPoolExecutor", broken)
    index_repository(tmp_path, full=True, enable_vec=False)
    nodes, edges = _graph(tmp_path)
    assert any(n.endswith("::run") for n in nodes)
    assert any(t == "CALLS" for _, _, t in edges)


def test_graph_is_written_in_chunks_and_a_crash_resumes_without_rewriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A huge ingest must not live in one transaction. After dying halfway, the next run
    rewrites only the files still missing, and still rebuilds the edges of those already
    written (they are resolved only at the end)."""
    _repo(tmp_path)
    index_repository(tmp_path, enable_vec=False)
    full_graph = _graph(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        branch = db.list_indexed_branches()[0]
        before = {p: r["file_hash"] for p, r in db.get_files_map(branch).items()}
    for i in range(12):  # every file changes; the rerun dies after 5 of them
        p = tmp_path / f"m{i}.py"
        p.write_text(p.read_text(encoding="utf-8") + f"\n# v2 {i}\n", encoding="utf-8")

    monkeypatch.setattr(indexer, "WRITE_CHUNK", 2)
    real = indexer.extract_many

    def dying(branch, items):  # type: ignore[no-untyped-def]
        for n, pair in enumerate(real(branch, items)):
            if n == 5:
                raise RuntimeError("killed")
            yield pair

    monkeypatch.setattr(indexer, "extract_many", dying)
    with pytest.raises(RuntimeError):
        index_repository(tmp_path, enable_vec=False)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        assert db.get_index_state(branch) is None
        after = {p: r["file_hash"] for p, r in db.get_files_map(branch).items()}
    assert sum(after[p] != before[p] for p in before) >= 2  # chunks of 2 were committed

    written = sum(after[p] != before[p] for p in before)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.struct_conn.execute("DELETE FROM code_edges")  # as if killed before resolving
        db.commit_structure()

    monkeypatch.setattr(indexer, "extract_many", real)
    summary = index_repository(tmp_path, enable_vec=False)
    assert summary.files_indexed == 12 - written
    assert summary.files_skipped == written + 1  # app.ts did not change
    assert _graph(tmp_path) == full_graph
