"""Memory author (ADR-075): who saved a memory, and memories of chosen agents wait for review."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.agents.mcp_server import create_mcp_server
from cognoia.agents.tool_service import CognoiaToolService
from cognoia.cli import app
from cognoia.config import load_config, save_config
from cognoia.memory_engine.safety import load_trust
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import export_memories, import_memories

runner = CliRunner()
FIELDS = {"what": "w", "why": "y", "where": "billing.py", "learned": "l"}


def _repo(root: Path, **cfg: object) -> Path:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "billing.py").write_text("def charge_invoice(amount):\n    return amount\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(root)]).exit_code == 0
    if cfg:
        conf = load_config(root)
        for key, value in cfg.items():
            setattr(conf, key, value)
        save_config(root, conf)
    return root


def test_author_comes_from_cognoia_agent_and_is_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path)
    monkeypatch.setenv("COGNOIA_AGENT", "qwen-1")
    res = runner.invoke(app, ["remember", "-t", "Charge rounds up", "--what", "w", "--why", "y",
                              "--where", "billing.py", "--learned", "l", "--path", str(root)])
    assert res.exit_code == 0, res.output
    monkeypatch.delenv("COGNOIA_AGENT")
    anonymous = CognoiaToolService(root).remember(kind="decision", title="No name", **FIELDS)["memory_id"]

    with CognoiaDB(root, enable_vec=False) as db:
        by_title = {m.title: m for m in db.list_memories()}
        assert by_title["Charge rounds up"].author == "qwen-1"
        assert by_title["No name"].author is None
        assert load_trust(db).is_trusted(by_title["Charge rounds up"])  # not on the review list
    detail = CognoiaToolService(root).inspect_context(by_title["Charge rounds up"].id)
    assert detail["memory"]["author"] == "qwen-1"
    assert "author" not in CognoiaToolService(root).inspect_context(anonymous)["memory"]


def test_memories_of_listed_agents_wait_for_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path, review_memories_from=["local"])
    monkeypatch.setenv("COGNOIA_AGENT", "local")
    mem_id = CognoiaToolService(root).remember(kind="gotcha", title="Small model note", **FIELDS)["memory_id"]
    monkeypatch.setenv("COGNOIA_AGENT", "claude-1")
    trusted = CognoiaToolService(root).remember(kind="gotcha", title="Lead note", **FIELDS)["memory_id"]

    with CognoiaDB(root, enable_vec=False) as db:
        trust = load_trust(db)
        assert not trust.is_trusted(db.get_memory(mem_id))
        assert trust.is_trusted(db.get_memory(trusted))
    assert CognoiaToolService(root).inspect_context(mem_id)["memory"]["verified"] is False
    review = runner.invoke(app, ["memory", "review", "--path", str(root)])
    assert mem_id in review.output and "by local" in review.output
    assert runner.invoke(app, ["memory", "verify", mem_id, "--path", str(root)]).exit_code == 0
    assert "verified" not in CognoiaToolService(root).inspect_context(mem_id)["memory"]


def test_mcp_client_name_is_the_author(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client
    from mcp.types import Implementation

    monkeypatch.delenv("COGNOIA_AGENT", raising=False)
    root = _repo(tmp_path)

    async def call() -> dict:
        async with Client(create_mcp_server(root), client_info=Implementation(name="qwen-code", version="1")) as c:
            return (await c.call_tool("remember", {"kind": "decision", "title": "From MCP", **FIELDS})).data

    mem_id = asyncio.run(call())["memory_id"]
    with CognoiaDB(root, enable_vec=False) as db:
        assert db.get_memory(mem_id).author == "qwen-code"


def test_export_keeps_author_only_when_known(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _repo(tmp_path / "a")
    svc = CognoiaToolService(root)
    monkeypatch.delenv("COGNOIA_AGENT", raising=False)
    svc.remember(kind="decision", title="Old style", **FIELDS)
    monkeypatch.setenv("COGNOIA_AGENT", "agy")
    svc.remember(kind="decision", title="With author", **FIELDS)
    out = tmp_path / "m.jsonl"
    with CognoiaDB(root, enable_vec=False) as db:
        export_memories(db, out)
    recs = {r["title"]: r for r in map(json.loads, out.read_text().splitlines())}
    assert "author" not in recs["Old style"]  # same bytes as before the field existed
    assert recs["With author"]["author"] == "agy"

    other = _repo(tmp_path / "b")
    with CognoiaDB(other, enable_vec=False) as db:
        import_memories(db, out)
        assert {m.title: m.author for m in db.list_memories()} == {"Old style": None, "With author": "agy"}
