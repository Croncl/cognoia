"""Machine-wide slots for quest runners that share a resource, e.g. one GPU (ADR-084).

Runners configured with the same `exclusive` group (`quest_exclusive` for the default runner,
`exclusive` in `[quest_agents.<name>]`) never run at the same time on this machine, in any
project: two local models loading together would overload the GPU and RAM. The slot is an OS
file lock (`flock`, `msvcrt.locking` on Windows), so a runner that dies frees it at once.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

POLL_SECONDS = 5.0


def locks_dir() -> Path:
    """`$COGNOIA_LOCKS_DIR`, else `<XDG data dir>/cognoia/locks`: one place for every project."""
    if os.environ.get("COGNOIA_LOCKS_DIR"):
        return Path(os.environ["COGNOIA_LOCKS_DIR"])
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "cognoia" / "locks"


def _lock_path(group: str) -> Path:
    return locks_dir() / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', group)}.lock"


def _try_lock(fd: int) -> bool:
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt

        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def slot_holder(group: str) -> dict | None:
    """Who holds the slot of `group` now ({pid, holder, since}), or None when it is free."""
    path = _lock_path(group)
    if not path.exists():
        return None
    fd = os.open(path, os.O_RDWR)
    try:
        if _try_lock(fd):
            return None  # free (the lock goes away when fd closes)
        try:
            return json.loads(path.read_text(encoding="utf-8") or "{}") or {}
        except (OSError, ValueError):
            return {}
    finally:
        os.close(fd)


@contextlib.contextmanager
def machine_slot(
    group: str, *, holder: str, echo: Callable[[str], None] = lambda _m: None, poll: float = POLL_SECONDS
) -> Iterator[None]:
    """Wait until no other runner of `group` runs on this machine, then hold the slot.

    An empty group means no limit. The holder (who and since when) is written into the lock
    file so a waiting runner, `quest board` and the viewer can say what it waits for.
    """
    if not group:
        yield
        return
    path = _lock_path(group)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        told = False
        while not _try_lock(fd):
            if not told:
                other = slot_holder(group) or {}
                echo(f"waiting for the '{group}' slot, held by {other.get('holder', 'another runner')} "
                     f"(pid {other.get('pid', '?')}) since {other.get('since', '?')}")
                told = True
            time.sleep(poll)
        info = {"pid": os.getpid(), "holder": holder, "since": time.strftime("%Y-%m-%dT%H:%M:%S")}
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, json.dumps(info).encode())
        yield
    finally:
        with contextlib.suppress(OSError):
            os.ftruncate(fd, 0)
        os.close(fd)  # closing the descriptor releases the lock
