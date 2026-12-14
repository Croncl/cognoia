"""Large documents in the graph (ADR-044): chunks, plain-text sections, PDF pages, digest."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from cognoia.agents.tool_service import CognoiaToolService
from cognoia.ast_engine.detect import discover_single_file
from cognoia.ast_engine.digest import digest_file
from cognoia.ast_engine.indexer import index_repository
from cognoia.ast_engine.sql_docs import DOC_CHUNK_CHARS, chunk_lines, extract_markdown_doc
from cognoia.cli import app
from cognoia.config import CognoiaConfig


def _make_pdf(path: Path, pages: list[str]) -> None:
    pypdf = pytest.importorskip("pypdf")
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = pypdf.PdfWriter()
    font = w._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    for text in pages:
        page = w.add_blank_page(612, 792)
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode() if text else b"")
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        page[NameObject("/Contents")] = w._add_object(stream)
    w.write(str(path))


def test_chunk_lines_covers_every_line_within_the_limit() -> None:
    lines = [f"line {i} " + "x" * 50 for i in range(200)]
    lines[40] = ""  # a paragraph break the chunker may cut at
    lines.append("y" * (DOC_CHUNK_CHARS * 2))  # one over-long line is split too
    chunks = chunk_lines(lines, first_line=10)
    assert len(chunks) > 3
    assert chunks[0][0] == 10 and chunks[-1][1] == 10 + len(lines) - 1
    assert all(len(text) <= DOC_CHUNK_CHARS + 100 for _, _, text in chunks)
    joined = "".join(text.replace("\n", "") for _, _, text in chunks)
    assert joined.count("line ") == 199 and joined.count("y") >= DOC_CHUNK_CHARS * 2


def test_long_markdown_section_keeps_its_first_id_and_all_text_is_searchable() -> None:
    body = "\n".join(f"Paragraph {i}: call `load_settings` here. " + "z" * 80 for i in range(120))
    md = f"# Intro\nshort\n\n# Setup\n{body}\n"
    ext = extract_markdown_doc(branch="b", rel_path="docs/guide.md", source_text=md)
    ids = [n.id for n in ext.nodes if n.kind == "doc_section"]
    assert "b:docs/guide.md::sec_001" in ids and "b:docs/guide.md::sec_001_2" in ids
    setup = [n for n in ext.nodes if n.id.startswith("b:docs/guide.md::sec_001")]
    assert "Paragraph 119" in "".join(n.content_for_fts for n in setup)
    assert all(n.name.startswith("Setup (") for n in setup)
    assert any(e.target_name == "load_settings" and e.edge_type == "DOCUMENTS" for e in ext.raw_edges)


def test_plain_text_and_rst_get_sections_and_prose_references() -> None:
    rst = "Overview\n========\nThe parse_config step runs first.\n\nUsage\n-----\nCall ConfigLoader.\n"
    ext = extract_markdown_doc(branch="b", rel_path="README.rst", source_text=rst, plain=True)
    names = [n.name for n in ext.nodes if n.kind == "doc_section"]
    assert names == ["Overview", "Usage"]
    targets = {e.target_name for e in ext.raw_edges}
    assert {"parse_config", "ConfigLoader"} <= targets


def test_documents_have_their_own_size_limit(tmp_path: Path) -> None:
    big = "word " * 300_000  # ~1.5 MB
    (tmp_path / "manual.txt").write_text(big, encoding="utf-8")
    (tmp_path / "huge.py").write_text("x = 1\n" + "#" * 1_200_000, encoding="utf-8")
    cfg = CognoiaConfig()
    assert discover_single_file(tmp_path, "manual.txt", cfg) is not None
    assert discover_single_file(tmp_path, "huge.py", cfg) is None


def test_pdf_pages_are_chunks_linked_to_code_and_inspect_returns_the_text(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("def parse_config(x):\n    return x\n", encoding="utf-8")
    _make_pdf(tmp_path / "manual.pdf", ["Intro page", "Then call parse_config to load settings", ""])
    index_repository(tmp_path, full=True, enable_vec=False)

    svc = CognoiaToolService(tmp_path)
    res = svc.inspect_context("manual.pdf::page_002")
    assert res["found"] and res["target"]["pages"] == "2"
    assert "parse_config to load settings" in res["text"]
    assert any("DOCUMENTS parse_config" in line for line in res["neighbors"]["app.py"])
    hits = svc.query_brain("load settings")["hits"]
    assert any(h["id"] == "manual.pdf::page_002" and h.get("pages") == "2" for h in hits)


def test_digest_copies_indexes_and_reports(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def parse_config(x):\n    return x\n", encoding="utf-8")
    outside = tmp_path / "spec.pdf"
    _make_pdf(outside, ["Use parse_config", "Second page", ""])

    assert "cognoia init" in digest_file(repo, outside).problem  # no index yet

    index_repository(repo, full=True, enable_vec=False)
    rep = digest_file(repo, outside)
    assert rep.ok and rep.copied and rep.rel_path == "docs/inputs/spec.pdf"
    assert (rep.chunks, rep.pages, rep.empty_pages, rep.linked_symbols) == (2, 3, 1, 1)
    assert [cid for cid, _ in rep.outline] == ["docs/inputs/spec.pdf::page_001", "docs/inputs/spec.pdf::page_002"]
    assert digest_file(repo, outside).rel_path == "docs/inputs/spec.pdf"  # same file: no copy -2

    blank = tmp_path / "scan.pdf"
    _make_pdf(blank, ["", ""])
    assert "OCR" in digest_file(repo, blank).problem

    (repo / ".cognoiaignore").write_text("private/\n", encoding="utf-8")
    (repo / "private").mkdir()
    (repo / "private" / "notes.md").write_text("# Notes\n", encoding="utf-8")
    assert "ignored" in digest_file(repo, repo / "private" / "notes.md").problem

    result = CliRunner().invoke(app, ["digest", str(outside), "--path", str(repo)])
    assert result.exit_code == 0, result.output
    assert "2 chunks, 3 pages" in result.output and "inspect_context" in result.output
    bad = CliRunner().invoke(app, ["digest", str(tmp_path / "missing.pdf"), "--path", str(repo)])
    assert bad.exit_code == 1
