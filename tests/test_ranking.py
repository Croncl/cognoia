"""Ranking prefers symbols over documentation sections and whole files (order only)."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.cli import app
from cognoia.memory_engine import retriever
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.storage.db import CognoiaDB

runner = CliRunner()


def test_symbol_outranks_doc_section_with_the_same_words(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "README.md").write_text(
        "# Guide\n\n## Invoice rounding\n\nInvoice rounding happens when invoices are charged.\n",
        encoding="utf-8",
    )
    (tmp_path / "billing.py").write_text(
        'def invoice_rounding(amount):\n    """Invoice rounding for charged invoices."""\n    return round(amount, 2)\n',
        encoding="utf-8",
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        res = HybridRetriever(db).search("invoice rounding charged invoices", branch="main", scope="code")
    ids = [h.entity_id for h in res.hits]
    assert ids[0] == "main:billing.py::invoice_rounding", ids
    assert any("README.md" in i for i in ids)  # docs still returned, just after the symbol


def test_doc_sections_only_fill_slots_left_by_symbols(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # weight 1.0: on a repo this small the 0.7 weight alone already reorders; test the cap by itself
    monkeypatch.setattr(retriever, "BROAD_NODE_WEIGHT", 1.0)
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    sections = "".join(
        f"## Invoice rounding {n}\n\nInvoice rounding of charged invoices, rounding invoices again.\n\n"
        for n in ("one", "two", "three")
    )
    (tmp_path / "README.md").write_text("# Guide\n\n" + sections, encoding="utf-8")
    (tmp_path / "billing.py").write_text(
        "def round_total(amount):\n    # rounding\n    return round(amount, 2)\n\n\n"
        "def charge(total):\n    # charged\n    return total\n",
        encoding="utf-8",
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    def broad_before_last_symbol(scope: str) -> tuple[int, int]:
        with CognoiaDB(tmp_path, enable_vec=False) as db:
            hits = HybridRetriever(db).search("invoice rounding charged invoices", branch="main", scope=scope).hits
        is_doc = ["README.md" in h.entity_id for h in hits]
        last_symbol = max(i for i, d in enumerate(is_doc) if not d)
        return sum(is_doc[:last_symbol]), sum(is_doc)

    assert broad_before_last_symbol("code") == (0, broad_before_last_symbol("code")[1])
    assert broad_before_last_symbol("code")[1] >= 2  # docs still fill the empty slots
    assert broad_before_last_symbol("all")[0] <= 1


def test_extract_identifiers_skips_plain_words() -> None:
    from cognoia.memory_engine.retriever import extract_identifiers

    text = "como funciona gerar_chunks, o HybridRetriever.search e o TabPresence ao buscar e construir BM25?"
    assert extract_identifiers(text) == ["gerar_chunks", "HybridRetriever.search", "TabPresence"]


def test_symbol_named_in_a_sentence_ranks_first_and_is_strong(tmp_path: Path) -> None:
    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "chunking.py").write_text(
        "def gerar_chunks(docs):\n    return docs\n\n\ndef outra_coisa():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_busca.py").write_text(
        "def test_busca_bm25_funciona_com_chunks():\n    assert True\n", encoding="utf-8"
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--path", str(tmp_path)]).exit_code == 0

    with CognoiaDB(tmp_path, enable_vec=False) as db:
        res = HybridRetriever(db).search("como funciona gerar_chunks e a busca bm25 com chunks?", branch="main")
    assert res.hits[0].entity_id == "main:chunking.py::gerar_chunks", [h.entity_id for h in res.hits]
    assert res.confidence == "STRONG"  # so the prompt hook injects it


def test_prompt_recall_stays_quiet_on_chit_chat_and_unrelated_hits(tmp_path: Path) -> None:
    from cognoia.agents.claude_hooks import content_words, handle_prompt_submit

    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "viewer.js").write_text("function fit() { return 'ok sim pode seguir'; }\n", encoding="utf-8")
    (tmp_path / "billing.py").write_text(
        'def charge_invoice(amount):\n    """Charge the invoice amount and round the invoice total."""\n    return amount\n',
        encoding="utf-8",
    )
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--agent", "none", "--path", str(tmp_path)]).exit_code == 0

    assert content_words("ok, pode seguir") == []
    for chat in ("ok", "sim", "pode seguir", "chamei la", "valeu, obrigado"):
        assert handle_prompt_submit(tmp_path, chat)["inject"] is False, chat

    named = handle_prompt_submit(tmp_path, "por que charge_invoice arredonda?")
    assert named["inject"] and "charge_invoice" in named["text"]
    topical = handle_prompt_submit(
        tmp_path, "where do we round the invoice total when charging?", session_id="other"
    )
    assert topical["inject"] and "charge_invoice" in topical["text"] and "fit" not in topical["text"]


def test_guard_refuses_once_then_advises_on_shell_code_exploration(tmp_path: Path) -> None:
    from cognoia.agents.claude_hooks import (
        handle_pre_tool_use,
        handle_session_start,
        looks_like_code_exploration,
    )
    from cognoia.agents.tool_service import CognoiaToolService

    # commands an agent really ran on previdIA_MBA, and ordinary shell work
    explore = [
        'cd repo; grep -n "^def " src/previdia/chunking.py; sed -n 1,40p src/previdia/chunking.py',
        "sed -n 621,641p src/previdia/chunking.py",
        "ls src/previdia app; grep -n 'def ' src/previdia/ferramentas.py | head -50",
        "cat app/servico.py",
        "rg consultar_normas",
    ]
    ordinary = [
        "git status --short", "uv run pytest -q", "docker ps", "ls -la", "cat README.md", "pip check",
        # false positives seen live: grep filtering output, and a script that only *contains* grep
        "uv run pytest -q 2>&1 | grep -E 'FAILED|passed' | head -8",
        "git log --oneline | head -3",
        "python3 - <<'EOF'\nprint('grep -E x src/a.py; sed -n 1,2p b.py')\nEOF",
    ]
    assert all(looks_like_code_exploration(c) for c in explore)
    assert not any(looks_like_code_exploration(c) for c in ordinary)

    repo = pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "app.py").write_text("def compute(x):\n    return x\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    assert runner.invoke(app, ["init", "--no-vec", "--agent", "none", "--path", str(tmp_path)]).exit_code == 0
    cfg_path = tmp_path / ".cognoia" / "config.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace('guard_mode = "advise"', 'guard_mode = "deny_once"'),
        encoding="utf-8",
    )
    start = handle_session_start(tmp_path)
    assert "mcp__cognoia__inspect_context" in start["text"]

    bash = lambda cmd: handle_pre_tool_use(tmp_path, "Bash", {"command": cmd})
    assert bash("git status")["decision"] == "allow"
    refused, first, second, third = (bash("grep -rn compute app.py") for _ in range(4))
    assert refused["decision"] == "deny" and "mcp__cognoia__query_brain" in refused["reason"]
    assert "ToolSearch" not in start["text"] + refused["reason"]  # the two tools load upfront
    assert first["decision"] == second["decision"] == "advise" and third["decision"] == "allow"
    assert "mcp__cognoia__inspect_context" in first["reason"]

    # a re-fired SessionStart (e.g. MCP reconnect) must not bring the refusal back
    handle_session_start(tmp_path)
    assert bash("grep -rn compute app.py")["decision"] == "advise"

    # "advise" mode never refuses
    cfg_file = tmp_path / ".cognoia" / "config.toml"
    cfg_file.write_text(
        cfg_file.read_text(encoding="utf-8").replace('guard_mode = "deny_once"', 'guard_mode = "advise"'),
        encoding="utf-8",
    )
    handle_session_start(tmp_path)
    assert bash("grep -rn compute app.py")["decision"] == "advise"

    handle_session_start(tmp_path)  # new session: counter resets
    CognoiaToolService(tmp_path).query_brain("compute")  # graph consulted: no more advice
    assert bash("grep -rn compute app.py")["decision"] == "allow"
