"""State shared by the `CognoiaDB` mixins: the two connections and what was loaded."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from cognoia.config import CognoiaConfig


class StoreBase:
    """Attributes `CognoiaDB.__init__` sets; the mixins only read them."""

    repo_root: Path
    config: CognoiaConfig
    struct_conn: sqlite3.Connection
    mem_conn: sqlite3.Connection
    vec_loaded: bool
