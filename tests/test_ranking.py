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
