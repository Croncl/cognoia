"""ADR-038: failures at the boundaries degrade Cognoia instead of breaking the agent."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cognoia.agents import claude_hooks, mcp_server
from cognoia.agents.claude_hooks import dispatch_hook_stdin
from cognoia.memory_engine.lifecycle import store_memory
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.storage.db import CognoiaDB


class _BrokenEmbedder:
    dim = 1024

    def encode_query(self, *a, **k):
        raise RuntimeError("model failed to load")

    def encode_memories(self, *a, **k):
        raise RuntimeError("model failed to load")

    def encode_code(self, *a, **k):
        raise RuntimeError("model failed to load")


def _log(tmp_path: Path) -> str:
    return (tmp_path / ".cognoia" / "errors.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("event", ["session-start", "prompt-submit", "pre-tool-use"])
def test_hook_error_answers_empty_and_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str) -> None:
    def boom(*a, **k):
        raise RuntimeError("database disk image is malformed")

    for name in ("handle_session_start", "handle_prompt_submit", "handle_pre_tool_use"):
        monkeypatch.setattr(claude_hooks, name, boom)

    out = dispatch_hook_stdin(tmp_path, event, json.dumps({"prompt": "x", "tool_name": "Grep"}))
    assert json.loads(out) == {}
    assert f"hook:{event}" in _log(tmp_path)
    assert "malformed" in _log(tmp_path)


def test_tolerant_tool_returns_structured_error(tmp_path: Path) -> None:
    def query_brain(question: str) -> dict:
        raise ValueError("no such table: code_nodes")

    wrapped = mcp_server._tolerant(tmp_path, query_brain)
    res = wrapped(question="x")
    assert "no such table" in res["error"]
    assert "grep" in res["hint"]
    assert wrapped.__name__ == "query_brain"
    assert "mcp:query_brain" in _log(tmp_path)


def test_tolerant_tool_passes_results_through(tmp_path: Path) -> None:
    assert mcp_server._tolerant(tmp_path, lambda: {"ok": 1})() == {"ok": 1}


def test_broken_embedder_falls_back_to_fts(tmp_path: Path) -> None:
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        db.vec_loaded = True  # make store_memory try the (broken) embedder
        mem_id = store_memory(
            db,
            kind="decision",
            title="Retry policy for uploads",
            body="Uploads retry three times with backoff.",
            branch="main",
            scope="global",
            embedder=_BrokenEmbedder(),
        )
        assert mem_id  # the memory is kept even though its vector failed
        db.vec_loaded = False
        retriever = HybridRetriever(db, embedder=_BrokenEmbedder())
        res = retriever.search("retry uploads backoff", branch="main")
        assert any(getattr(h, "id", None) == mem_id or mem_id in str(h) for h in res.hits)
        assert retriever.embedder is None
    assert "embedder:encode_query" in _log(tmp_path)
    assert "embedder:encode_memories" in _log(tmp_path)


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "﻿", "not json at all", "[1, 2]", "42", "null", '﻿{"source": "startup"}'],
)
def test_session_start_survives_odd_stdin(tmp_path: Path, raw: str) -> None:
    out = json.loads(dispatch_hook_stdin(tmp_path, "session-start", raw))
    assert isinstance(out, dict)
    assert not (tmp_path / ".cognoia" / "errors.log").exists()


def test_bom_prefixed_prompt_is_parsed_as_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(claude_hooks, "handle_prompt_submit", lambda root, prompt, *a, **k: seen.append(prompt) or {})
    dispatch_hook_stdin(tmp_path, "prompt-submit", '﻿{"prompt": "onde fica X?"}')
    assert seen == ["onde fica X?"]


def test_deeply_nested_file_does_not_abort_extraction() -> None:
    """A generated or minified file nested thousands of levels deep used to raise RecursionError
    and kill the whole index; now that file keeps the symbols found before the limit."""
    from cognoia.ast_engine.extract import extract_code_source

    depth = 6000
    src = "function first() { return 1; }\nconst deep = " + "[" * depth + "]" * depth + ";\n"
    ext = extract_code_source(branch="b", rel_path="gen.js", language="javascript", source_text=src)
    names = {n.id.split("::", 1)[1] for n in ext.nodes if n.kind != "file"}
    assert "first" in names
