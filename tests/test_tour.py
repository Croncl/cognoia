"""Guided tour (ADR-061): a deterministic reading order drawn from the graph."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.indexer import index_repository
from cognoia.ast_engine.tour import build_tour
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB

FILES = {
    "core/__init__.py": "",
    "core/store.py": (
        "def save_item(x):\n    return x\n\n\n"
        "def load_item(x):\n    return save_item(x)\n"
    ),
    "core/service.py": (
        "from core.store import load_item, save_item\n\n\n"
        "def process(x):\n    save_item(x)\n    return load_item(x)\n\n\n"
        "def cleanup(x):\n    return save_item(x)\n"
    ),
    "app/cli.py": (
        "from core.service import cleanup, process\n\n\n"
        "def main():\n    process(1)\n    cleanup(2)\n"
    ),
    "examples/demo.py": (
        "from core.service import cleanup, process\n\n\n"
        "def run_demo():\n    process(3)\n    cleanup(4)\n"
    ),
    "tests/test_service.py": (
        "from core.service import cleanup, process\n\n\n"
        "def test_process():\n    process(1)\n    cleanup(1)\n"
    ),
}


def _project(root: Path) -> str:
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return index_repository(root, full=True, enable_vec=False).branch


def test_tour_starts_at_entry_and_skips_tests_and_examples(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        tour = build_tour(db, branch, tmp_path)
        again = build_tour(db, branch, tmp_path)

    steps = tour["steps"]
    assert steps, tour
    first = steps[0]
    assert (first["name"], first["why"], first["file_path"]) == ("main", "entry", "app/cli.py")
    assert first["role"] == "cli"
    assert [s["step"] for s in steps] == list(range(1, len(steps) + 1))

    paths = [s["file_path"] for s in steps]
    assert len(paths) == len(set(paths))  # one step per file
    assert not any(p.startswith(("tests/", "examples/")) for p in paths)
    assert {s["name"] for s in steps} & {"process", "save_item"}
    assert all(s["reason"] for s in steps)
    assert [s["id"] for s in again["steps"]] == [s["id"] for s in steps]  # deterministic


def test_tour_cli_and_mcp_mode(tmp_path: Path) -> None:
    _project(tmp_path)
    out = CliRunner().invoke(app, ["tour", "--json", "--path", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert '"main"' in out.output

    res = CognoiaToolService(tmp_path).graph_overview(mode="tour")
    assert res["mode"] == "tour"
    assert res["steps"][0]["name"] == "main"
    assert "id" not in res["steps"][0]


def test_viewer_tour_endpoint(tmp_path: Path) -> None:
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen

    from cognoia.viewer.server import make_viewer_handler

    _project(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/tour") as resp:
            res = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
    assert res["steps"][0]["name"] == "main"
    assert 'id="tour-start"' in page
