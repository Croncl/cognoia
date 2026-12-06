"""Ranking prefers symbols over documentation sections and whole files (order only)."""

from __future__ import annotations

from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.cli import app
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
    topical = handle_prompt_submit(tmp_path, "where do we round the invoice total when charging?")
    assert topical["inject"] and "charge_invoice" in topical["text"] and "fit" not in topical["text"]
