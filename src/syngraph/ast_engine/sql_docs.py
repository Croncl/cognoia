"""Extractors for SQL schemas (`REFERENCES`), Markdown docs (`DOCUMENTS`), and PDFs."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from syngraph.ast_engine.extract import FileExtraction, RawEdgeRef
from syngraph.storage.db import CodeNodeInput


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
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?P<kind>TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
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
                signature=f"CREATE {kind_kw.upper()} {raw_name}",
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


def extract_markdown_doc(
    *,
    branch: str,
    rel_path: str,
    source_text: str,
) -> FileExtraction:
    """Extract Markdown heading sections and emit `DOCUMENTS` refs to mentioned symbols."""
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
            content_for_fts=f"{rel_path}\n{source_text[:4000]}",
        )
    )

    sections: list[tuple[int, str, list[str]]] = []
    cur_title = Path(rel_path).stem
    cur_start = 1
    cur_lines: list[str] = []

    for lineno, line in enumerate(lines, start=1):
        heading = re.match(r"^#{1,4}\s+(.+)$", line)
        if heading:
            if cur_lines:
                sections.append((cur_start, cur_title, cur_lines))
            cur_title = heading.group(1).strip()
            cur_start = lineno
            cur_lines = [line]
        else:
            cur_lines.append(line)

    if cur_lines:
        sections.append((cur_start, cur_title, cur_lines))

    for idx, (start_line, title, sec_lines) in enumerate(sections):
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue
        sec_id = f"{branch}:{rel_path}::sec_{idx:03d}"
        extraction.nodes.append(
            CodeNodeInput(
                id=sec_id,
                branch=branch,
                kind="doc_section",
                name=title[:80],
                signature=title[:120],
                start_line=start_line,
                end_line=start_line + len(sec_lines) - 1,
                signature_hash=_sha256(title),
                body_hash=_sha256(sec_text),
                content_for_fts=f"{title}\n{sec_text[:2000]}",
            )
        )
        # Symbols referenced in backticks (`symbol_name`)
        for sym in set(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", sec_text)):
            extraction.raw_edges.append(
                RawEdgeRef(
                    src_id=sec_id,
                    target_name=sym,
                    edge_type="DOCUMENTS",
                    confidence="INFERRED",
                    source="ast",
                )
            )

    return extraction


def extract_pdf_doc(
    *,
    branch: str,
    rel_path: str,
    abs_path: Path,
) -> FileExtraction:
    """Extract PDF pages into `doc_section` nodes when `pypdf` is available."""
    extraction = FileExtraction()
    file_node_id = f"{branch}:{rel_path}::<file>"
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(str(abs_path))
        pages_text = [(i + 1, (page.extract_text() or "").strip()) for i, page in enumerate(reader.pages)]
    except (ImportError, OSError, ValueError):
        pages_text = []

    full_joined = "\n".join(txt for _, txt in pages_text if txt)
    extraction.nodes.append(
        CodeNodeInput(
            id=file_node_id,
            branch=branch,
            kind="doc_section",
            name=abs_path.name,
            signature=rel_path,
            start_line=1,
            end_line=max(1, len(pages_text)),
            signature_hash=_sha256(rel_path),
            body_hash=_sha256(full_joined or rel_path),
            content_for_fts=f"{rel_path}\n{full_joined[:4000]}",
        )
    )
    for page_num, txt in pages_text:
        if not txt:
            continue
        sec_id = f"{branch}:{rel_path}::page_{page_num:03d}"
        extraction.nodes.append(
            CodeNodeInput(
                id=sec_id,
                branch=branch,
                kind="doc_section",
                name=f"{abs_path.name}#p{page_num}",
                signature=f"Page {page_num}",
                start_line=page_num,
                end_line=page_num,
                signature_hash=_sha256(f"p{page_num}"),
                body_hash=_sha256(txt),
                content_for_fts=txt[:2000],
            )
        )
    return extraction
