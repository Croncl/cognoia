"""Short version of benchmarks/concurrency/stress.py (ADR-076): agents as separate processes
writing memories, editing and querying, running hooks and quests at the same time."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from cognoia.agents.claude_hooks import _load_session_state, _save_session_state

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git CLI")
def test_agents_in_parallel_lose_nothing_and_see_their_edits() -> None:
    sys.path.insert(0, str(ROOT / "benchmarks" / "concurrency"))  # spawned agents import it too
    try:
        from stress import run  # type: ignore[import-not-found]

        s = run(agents=3, worktrees=1, seconds=4)
    finally:
        sys.path.pop(0)
    assert s["crashed"] == []
    assert s["failures"] == 0, s["failure_kinds"]
    assert s["memories_missing"] == []
    assert all(v == 0 for k, v in s.items() if k.startswith("unsearchable_in_"))
    assert s["quests_inconsistent"] == [] and s["quests_claimed_twice"] == []
    assert s["session_state_valid"]


def test_session_state_is_swapped_in_whole(tmp_path: Path) -> None:
    (tmp_path / ".cognoia").mkdir()
    _save_session_state(tmp_path, {"sessions": {"a": {"seen": [1, 2]}}})
    _save_session_state(tmp_path, {"sessions": {"b": {"seen": [3]}}})
    files = sorted(p.name for p in (tmp_path / ".cognoia").iterdir())
    assert files == ["session_state.json"]  # no temp file left behind
    assert json.loads((tmp_path / ".cognoia" / "session_state.json").read_text())["sessions"] == {"b": {"seen": [3]}}
    assert _load_session_state(tmp_path)["sessions"] == {"b": {"seen": [3]}}
