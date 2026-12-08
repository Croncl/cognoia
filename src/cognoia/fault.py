"""Fault tolerance helpers (ADR-038): Cognoia degrades, it never breaks the agent's session.

Errors swallowed at the boundaries (hooks, MCP tools, embedder) are appended to
`.cognoia/errors.log` so they stay diagnosable.
"""

from __future__ import annotations

import contextlib
import traceback
from datetime import UTC, datetime
from pathlib import Path

ERROR_LOG = "errors.log"
MAX_LOG_BYTES = 512 * 1024


def log_error(repo_root: Path | None, where: str, exc: BaseException) -> None:
    """Append one traceback to `.cognoia/errors.log`; never raises."""
    if repo_root is None:
        return
    # logging must never be the thing that fails
    with contextlib.suppress(Exception):
        from cognoia.config import cognoia_dir

        path = cognoia_dir(repo_root) / ERROR_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(".log.1"))
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"--- {stamp} {where}\n{tb}")
