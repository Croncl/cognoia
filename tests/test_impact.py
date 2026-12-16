"""Diff impact (ADR-059): changed symbols from git hunks, dependents by reverse graph walk."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.impact import changed_lines, diff_impact
from cognoia.ast_engine.indexer import index_repository
from cognoia.cli import app
from cognoia.storage.db import CognoiaDB

STORE = "def save_item(x):\n    return x\n\n\ndef other():\n    return 1\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(root: Path) -> str:
    repo = pygit2.init_repository(str(root), initial_head="main")
    _write(root, ".gitignore", ".cognoia/\n")
    _write(root, "core/__init__.py", "")
    _write(root, "core/store.py", STORE)
    _write(root, "core/service.py", "from core.store import save_item\n\ndef run_service():\n    return save_item(1)\n")
    _write(root, "app/cli.py", "from core.service import run_service\n\ndef main():\n    return run_service()\n")
    _write(root, "tests/test_service.py", "from core.service import run_service\n\ndef test_run():\n    run_service()\n")
    repo.index.add_all()
    repo.index.write()
    sig = pygit2.Signature("Test", "test@example.com")
    repo.create_commit("HEAD", sig, sig, "init", repo.index.write_tree(), [])
    return index_repository(root, full=True, enable_vec=False).branch


def _names(rows: list[dict]) -> dict[str, int]:
    return {r["name"]: r["depth"] for r in rows}


def test_changed_body_marks_symbol_and_its_dependents(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    _write(tmp_path, "core/store.py", STORE.replace("return x\n", "return x * 2\n"))
    _write(tmp_path, "notes/new.py", "def fresh():\n    pass\n")

    lines = changed_lines(tmp_path)
    assert lines is not None
    assert lines["core/store.py"] == [(2, 2)]
    assert lines["notes/new.py"] is None  # untracked: the whole file is new
    assert ".cognoia/structure.db" not in lines  # ignored files stay out

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        res = diff_impact(db, branch, tmp_path)

    assert res["available"]
    assert _names(res["changed"]) == {"save_item": 0}  # `other` did not change
    impacted = _names(res["impacted"])
    assert impacted["run_service"] == 1
    assert impacted["main"] == 2
    assert impacted["test_run"] == 2
    assert next(r for r in res["impacted"] if r["name"] == "run_service")["edge_type"] == "CALLS"
    assert next(r for r in res["impacted"] if r["name"] == "test_run")["test"] is True
    assert res["unindexed_files"] == ["notes/new.py"]
    assert res["counts"]["tests"] >= 1
    # per file, uncapped, for the architecture diagram (ADR-065)
    assert res["per_file"]["core/store.py"] == {"changed": 1, "impacted": 0, "min_depth": 0}
    assert res["per_file"]["core/service.py"]["min_depth"] == 1

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        shallow = diff_impact(db, branch, tmp_path, max_depth=1)
    assert "main" not in _names(shallow["impacted"])


def test_clean_tree_and_bad_base(tmp_path: Path) -> None:
    branch = _repo(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        clean = diff_impact(db, branch, tmp_path)
        bad = diff_impact(db, branch, tmp_path, base="no-such-ref")
    assert clean["available"] and clean["changed"] == [] and clean["impacted"] == []
    assert bad["available"] is False


def test_no_git_repository(tmp_path: Path) -> None:
    _write(tmp_path, "a.py", "def f():\n    pass\n")
    assert changed_lines(tmp_path) is None


def test_cli_and_mcp_mode(tmp_path: Path) -> None:
    _repo(tmp_path)
    _write(tmp_path, "core/store.py", STORE.replace("return x\n", "return x * 2\n"))

    out = CliRunner().invoke(app, ["impact", "--json", "--path", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert '"run_service"' in out.output

    res = CognoiaToolService(tmp_path).graph_overview(mode="impact")
    assert res["mode"] == "impact"
    assert [r["name"] for r in res["changed"]] == ["save_item"]
    assert "id" not in res["impacted"][0]  # compact rows for the agent


def test_viewer_impact_endpoint(tmp_path: Path) -> None:
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen

    from cognoia.viewer.server import make_viewer_handler

    _repo(tmp_path)
    _write(tmp_path, "core/store.py", STORE.replace("return x\n", "return x * 2\n"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/impact?base=HEAD") as resp:
            res = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
    assert res["available"] and _names(res["changed"]) == {"save_item": 0}
    assert 'id="impact-run"' in page
