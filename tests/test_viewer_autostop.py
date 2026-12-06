"""`cognoia view` stops by itself once the last browser tab is gone."""

from __future__ import annotations

import socket
import threading
import urllib.request
from pathlib import Path

from cognoia.viewer.server import TabPresence, serve_viewer


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_presence_rules() -> None:
    clock = FakeClock()
    p = TabPresence(stale_after=90, grace=6, never_opened_after=600, clock=clock)

    clock.t = 599
    assert not p.should_stop()  # waiting for the first tab
    p.ping("a")
    clock.t = 650
    assert not p.should_stop()

    # reload: bye, then the new page pings inside the grace period
    p.bye("a")
    clock.t = 653
    assert not p.should_stop()
    p.ping("a2")

    # two tabs: closing one keeps serving
    p.ping("b")
    p.bye("a2")
    clock.t = 700
    p.ping("b")
    assert not p.should_stop()

    # last tab closed -> stop after the grace period
    p.bye("b")
    clock.t = 705
    assert not p.should_stop()
    clock.t = 707
    assert p.should_stop()


def test_presence_stops_when_tab_vanishes_without_bye() -> None:
    clock = FakeClock()
    p = TabPresence(stale_after=90, grace=6, clock=clock)
    p.ping("crashed")
    clock.t = 80
    assert not p.should_stop()
    clock.t = 91  # tab pruned as stale
    assert not p.should_stop()
    clock.t = 98
    assert p.should_stop()


def test_presence_stops_if_no_tab_ever_opens() -> None:
    clock = FakeClock()
    p = TabPresence(never_opened_after=600, clock=clock)
    clock.t = 601
    assert p.should_stop()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_server_exits_after_last_tab_closes(tmp_path: Path) -> None:
    port = _free_port()
    presence = TabPresence(grace=0.2, never_opened_after=30)
    thread = threading.Thread(
        target=serve_viewer,
        args=(tmp_path,),
        kwargs={"port": port, "open_browser": False, "presence": presence},
        daemon=True,
    )
    thread.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(f"{base}/api/ping?tab=t1", timeout=1)
            break
        except OSError:
            threading.Event().wait(0.05)

    thread.join(timeout=1.5)
    assert thread.is_alive()  # a tab is open

    urllib.request.urlopen(urllib.request.Request(f"{base}/api/bye?tab=t1", data=b"", method="POST"))
    thread.join(timeout=5)
    assert not thread.is_alive()
