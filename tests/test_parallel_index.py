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
