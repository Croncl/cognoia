"""memory.db is committed to Git, so new memories must reach the main file, not only the WAL."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from cognoia.memory_engine.lifecycle import store_memory
from cognoia.storage.db import CognoiaDB


def test_saved_memory_reaches_memory_db_while_another_connection_is_open(tmp_path: Path) -> None:
    with CognoiaDB(tmp_path, enable_vec=False):
        pass  # create the databases

    # a long-lived reader, like the MCP server or a hook, keeps memory.db open
    other = sqlite3.connect(tmp_path / ".cognoia" / "memory.db")
    other.execute("SELECT COUNT(*) FROM memories").fetchone()
    try:
        with CognoiaDB(tmp_path, enable_vec=False) as db:
            store_memory(db, kind="decision", title="Committed to git", body="must be in memory.db", branch="main")

        # what Git versions is memory.db alone: copy it without its -wal file
        snapshot = tmp_path / "snapshot.db"
        shutil.copy(tmp_path / ".cognoia" / "memory.db", snapshot)
        titles = [r[0] for r in sqlite3.connect(snapshot).execute("SELECT title FROM memories")]
        assert "Committed to git" in titles
    finally:
        other.close()
