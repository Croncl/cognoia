"""CPU threads and batch size follow what this process can actually use."""

from __future__ import annotations

import os

import pytest

from cognoia.memory_engine import embeddings as emb


@pytest.mark.parametrize(("free_gb", "batch"), [(20.0, 16), (8.0, 16), (5.0, 8), (4.0, 8), (2.5, 4), (0.1, 4)])
def test_cpu_batch_shrinks_with_free_ram(monkeypatch, free_gb: float, batch: int) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(emb, "_available_ram_gb", lambda: free_gb)
    assert emb._cpu_batch_size() == batch


def test_cpu_batch_default_when_ram_unknown(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(emb, "_available_ram_gb", lambda: None)
    assert emb._cpu_batch_size() == emb.CPU_BATCH_SIZE


def test_usable_cpus_respects_affinity(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {0, 1, 2}, raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 64)
    assert 1 <= emb._usable_cpus() <= 3


def test_available_ram_reads_meminfo() -> None:
    free = emb._available_ram_gb()
    if os.path.exists("/proc/meminfo"):
        assert free is not None and free > 0
    else:
        assert free is None
