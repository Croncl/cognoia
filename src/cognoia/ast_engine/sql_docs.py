"""Extractors for SQL schemas (`REFERENCES`), Markdown docs (`DOCUMENTS`), and PDFs."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from cognoia.ast_engine.records import FileExtraction, RawEdgeRef
from cognoia.storage.db import CodeNodeInput


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_sql_schema(
    *,
    branch: str,
    rel_path: str,
    source_text: str,
) -> FileExtraction:
    """Extract SQL tables/views and `REFERENCES` foreign key edges."""
    extraction = FileExtraction()
    lines = source_text.splitlines()
    file_node_id = f"{branch}:{rel_path}::<file>"
    extraction.nodes.append(
        CodeNodeInput(
            id=file_node_id,
            branch=branch,
            kind="file",
            name=Path(rel_path).name,
            signature=rel_path,
            start_line=1,
            end_line=max(1, len(lines)),
            signature_hash=_sha256(rel_path),
            body_hash=_sha256(source_text),
            content_for_fts=f"{rel_path}\n{source_text[:3000]}",
        )
    )

    stmt_pattern = re.compile(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?P<virtual>VIRTUAL\s+)?(?P<kind>TABLE|VIEW)\s+"
        r"(?:IF\s+NOT\s+EXISTS\s+)?"
        r"[`\"\[]?(?P<name>[A-Za-z_][A-Za-z0-9_.]*)[`\"\]]?",
        re.IGNORECASE,
    )
    matches = list(stmt_pattern.finditer(source_text))
    for idx, match in enumerate(matches):
        raw_name = match.group("name").split(".")[-1]
        kind_kw = match.group("kind").lower()
        start_pos = match.start()
        end_pos = matches[idx + 1].start() if idx + 1 < len(matches) else len(source_text)
        block = source_text[start_pos:end_pos]
        start_line = source_text[:start_pos].count("\n") + 1
        end_line = start_line + block.count("\n")

        node_id = f"{branch}:{rel_path}::{raw_name}"
        extraction.nodes.append(
            CodeNodeInput(
                id=node_id,
                branch=branch,
                kind="table" if kind_kw == "table" else "interface",
                name=raw_name,
                signature=f"CREATE {'VIRTUAL ' if match.group('virtual') else ''}{kind_kw.upper()} {raw_name}",
                start_line=start_line,
                end_line=end_line,
                signature_hash=_sha256(f"{kind_kw}:{raw_name}"),
                body_hash=_sha256(block.strip()),
                content_for_fts=f"{raw_name}\n{block[:2000]}",
            )
        )

        for ref_match in re.finditer(
            r"REFERENCES\s+[`\"\[]?([A-Za-z_][A-Za-z0-9_.]*)[`\"\]]?",
            block,
            re.IGNORECASE,
        ):
            target_table = ref_match.group(1).split(".")[-1]
            if target_table != raw_name:
                extraction.raw_edges.append(
                    RawEdgeRef(
                        src_id=node_id,
                        target_name=target_table,
                        edge_type="REFERENCES",
                        confidence="EXTRACTED",
                        source="ast",
                    )
                )

    return extraction


# ---------------------------------------------------------------------------
# Documents: Markdown, plain text and PDF, cut into chunks (ADR-044)
# ---------------------------------------------------------------------------
# A chunk is what an agent gets back from `inspect_context`: ~600 tokens, inside the default
# `token_budget_tool` (800) with room for the metadata. Long sections and pages are split so
# that a question about page 40 of a manual costs one chunk, not the whole file.
DOC_CHUNK_CHARS = 2400

# Names in prose that look like code: `x`, foo(), snake_case, CamelCase. Unknown names are
# dropped by edge resolution, so a false match costs nothing but a lookup.
_BACKTICK_REF = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
_PROSE_REFS = (
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\(\)"),
    re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b"),
    re.compile(r"\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b"),
)
_SETEXT_RULE = re.compile(r"^\s*([=\-~^\"'`#*+])\1{2,}\s*$")
_MD_HEADING = re.compile(r"^#{1,4}\s+(.+)$")


def chunk_lines(
    lines: list[str], first_line: int, max_chars: int = DOC_CHUNK_CHARS
) -> list[tuple[int, int, str]]:
    """Pack lines into `(start_line, end_line, text)` chunks of at most ~`max_chars`.

    Cuts preferably at a blank line (paragraph end) in the second half of the chunk; a line
    longer than `max_chars` (minified text, PDF pages without breaks) is split in pieces that
    keep its line number.
    """
    pieces: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        ln = first_line + i
        if len(line) <= max_chars:
            pieces.append((ln, line))
        else:
            pieces.extend((ln, line[j : j + max_chars]) for j in range(0, len(line), max_chars))

    chunks: list[tuple[int, int, str]] = []
    buf: list[tuple[int, str]] = []
    size = 0

    def _emit(part: list[tuple[int, str]]) -> None:
        text = "\n".join(t for _, t in part).strip()
        if text:
            chunks.append((part[0][0], part[-1][0], text))

    for ln, text in pieces:
        if buf and size + len(text) + 1 > max_chars:
            cut = len(buf)
            for k in range(len(buf) - 1, len(buf) // 2, -1):
                if not buf[k][1].strip():
                    cut = k + 1
                    break
            _emit(buf[:cut])
            buf = buf[cut:]
            size = sum(len(t) + 1 for _, t in buf)
        buf.append((ln, text))
        size += len(text) + 1
    if buf:
        _emit(buf)
    return chunks


def _doc_refs(text: str, prose: bool) -> set[str]:
    refs = set(_BACKTICK_REF.findall(text))
    if prose:
        for rx in _PROSE_REFS:
            refs.update(rx.findall(text))
    return {r for r in refs if len(r) > 2}


def _sections(lines: list[str], default_title: str, *, plain: bool) -> list[tuple[int, str, list[str]]]:
    """`(start_line, title, lines)` per heading. Markdown `#`; in plain text also setext /
    reStructuredText underlines (`Title` over `=====`)."""
    sections: list[tuple[int, str, list[str]]] = []
    title, start, cur = default_title, 1, []
    i = 0
    while i < len(lines):
        line = lines[i]
        heading: str | None = None
        consumed = 1
        if m := _MD_HEADING.match(line):
            heading = m.group(1).strip()
        elif (
            plain
            and line.strip()
            and i + 1 < len(lines)
            and _SETEXT_RULE.match(lines[i + 1])
            and len(lines[i + 1].strip()) >= min(len(line.strip()), 3)
            and len(line.strip()) <= 120
        ):
            heading, consumed = line.strip(), 2
        if heading is not None:
            if cur:
                sections.append((start, title, cur))
            title, start, cur = heading, i + 1, list(lines[i : i + consumed])
        else:
            cur.append(line)
        i += consumed
    if cur:
        sections.append((start, title, cur))
    return sections


def _chunk_nodes(
    extraction: FileExtraction,
    *,
    branch: str,
    rel_path: str,
    base_id: str,
    title: str,
    signature: str,
    chunks: list[tuple[int, int, str]],
    prose: bool,
) -> None:
    """One `doc_section` node per chunk. The first keeps `base_id` (stable for memories
    anchored before chunking existed); the next are `base_id_2`, `base_id_3`..."""
    total = len(chunks)
    for k, (start, end, text) in enumerate(chunks, start=1):
        suffix = f" ({k}/{total})" if total > 1 else ""
        node_id = f"{branch}:{rel_path}::{base_id}" + (f"_{k}" if k > 1 else "")
        extraction.nodes.append(
            CodeNodeInput(
                id=node_id,
                branch=branch,
                kind="doc_section",
                name=(title[:80] + suffix),
                signature=(signature[:120] + suffix),
                start_line=start,
                end_line=end,
                signature_hash=_sha256(signature),
                body_hash=_sha256(text),
                content_for_fts=f"{title}\n{text}",
            )
        )
        for sym in _doc_refs(text, prose):
            extraction.raw_edges.append(
                RawEdgeRef(src_id=node_id, target_name=sym, edge_type="DOCUMENTS", confidence="INFERRED", source="ast")
            )


def _file_node(branch: str, rel_path: str, text: str, n_lines: int, fts: str) -> CodeNodeInput:
    return CodeNodeInput(
        id=f"{branch}:{rel_path}::<file>",
        branch=branch,
        kind="file",
        name=Path(rel_path).name,
        signature=rel_path,
        start_line=1,
        end_line=max(1, n_lines),
        signature_hash=_sha256(rel_path),
        body_hash=_sha256(text or rel_path),
        content_for_fts=fts,
    )


def extract_markdown_doc(*, branch: str, rel_path: str, source_text: str, plain: bool = False) -> FileExtraction:
    """Heading sections (Markdown `#`; setext/RST underlines in plain text), each cut into
    chunks of ~DOC_CHUNK_CHARS, with `DOCUMENTS` refs to code names mentioned in them."""
    extraction = FileExtraction()
    lines = source_text.splitlines()
    sections = _sections(lines, Path(rel_path).stem, plain=plain)
    outline = "\n".join(t for _, t, _ in sections)
    fts = f"{rel_path}\n{source_text[:4000]}" if not plain else f"{rel_path}\n{outline[:4000]}"
    extraction.nodes.append(_file_node(branch, rel_path, source_text, len(lines), fts))
    for idx, (start_line, title, sec_lines) in enumerate(sections):
        chunks = chunk_lines(sec_lines, start_line)
        if not chunks:
            continue
        _chunk_nodes(
            extraction, branch=branch, rel_path=rel_path, base_id=f"sec_{idx:03d}",
            title=title, signature=title, chunks=chunks, prose=plain,
        )
    return extraction


def _pdf_outline_titles(reader: object) -> dict[int, str]:
    """`{page_index: title}` from the PDF bookmarks (the first title that starts on a page)."""
    titles: dict[int, str] = {}

    def _visit(items: object) -> None:
        for item in items or []:  # type: ignore[union-attr]
            if isinstance(item, list):
                _visit(item)
                continue
            try:
                page = reader.get_destination_page_number(item)  # type: ignore[attr-defined]
                title = str(item.title).strip()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001, S112 - broken bookmarks are common; ignore them
                continue
            if title and page is not None and page >= 0:
                titles.setdefault(page, title)

    try:
        _visit(reader.outline)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001, S110 - an unreadable outline only loses titles
        pass
    return titles


def read_pdf_pages(abs_path: Path) -> tuple[list[tuple[int, str]], dict[int, str], str | None]:
    """`(pages, outline_titles, problem)`: text per page (1-based), bookmark titles by page
    index, and why nothing could be read (missing pypdf, encrypted, corrupt) or None."""
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError:
        return [], {}, "pypdf is not installed"
    try:
        reader = PdfReader(str(abs_path))
        if reader.is_encrypted and not reader.decrypt(""):
            return [], {}, "encrypted PDF (password required)"
        pages = [(i + 1, (page.extract_text() or "").strip()) for i, page in enumerate(reader.pages)]
        return pages, _pdf_outline_titles(reader), None
    except Exception as exc:  # noqa: BLE001 - pypdf raises many error types on bad files
        return [], {}, f"unreadable PDF: {type(exc).__name__}"


def extract_pdf_doc(*, branch: str, rel_path: str, abs_path: Path) -> FileExtraction:
    """One chunk node per page (long pages split), named after the bookmark section the page
    belongs to; `start_line`/`end_line` are page numbers. Scanned pages have no text layer
    and yield no chunk (OCR is out of scope)."""
    extraction = FileExtraction()
    pages, titles, _ = read_pdf_pages(abs_path)
    outline = "\n".join(titles[k] for k in sorted(titles))
    full = "\n".join(t for _, t in pages if t)
    extraction.nodes.append(
        _file_node(branch, rel_path, full, len(pages), f"{rel_path}\n{outline[:4000] or full[:4000]}")
    )
    section = abs_path.stem
    for page_num, text in pages:
        section = titles.get(page_num - 1, section)
        if not text:
            continue
        chunks = [(page_num, page_num, t) for _, _, t in chunk_lines(text.splitlines(), 1)]
        _chunk_nodes(
            extraction, branch=branch, rel_path=rel_path, base_id=f"page_{page_num:03d}",
            title=f"{section} · p{page_num}", signature=f"Page {page_num}: {section}",
            chunks=chunks, prose=True,
        )
    return extraction
