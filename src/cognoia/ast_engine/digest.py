"""`cognoia digest`: bring a large document (or any indexable file) into the graph now (ADR-044).

Documents dropped into a repository are indexed by the normal paths too (full index, and the
live refresh before each graph query). `digest` is the explicit entry point for a file the
user hands over: it copies a file from outside the repository into it, indexes it at once,
and reports what the graph got (chunks, pages, outline, size in tokens) and what it could not
read (scanned PDF without a text layer, encrypted PDF, file over the size limit), so nobody
finds out later that "the manual" was never searchable.

The agent then asks `query_brain` and receives one chunk at a time from `inspect_context`,
instead of reading the whole file.
"""

from __future__ import annotations

import filecmp
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from cognoia.ast_engine.detect import classify_file, discover_single_file
from cognoia.ast_engine.refresh import store_items
from cognoia.config import CognoiaConfig, load_config, load_ignore_spec, structure_db_path
from cognoia.git_bridge.diff import get_git_context
from cognoia.storage.db import CognoiaDB

DEFAULT_COPY_DIR = "docs/inputs"


@dataclass
class DigestReport:
    source: str
    rel_path: str = ""
    copied: bool = False
    kind: str = ""
    chunks: int = 0
    pages: int = 0
    empty_pages: int = 0
    chars: int = 0
    linked_symbols: int = 0
    outline: list[tuple[str, str]] = field(default_factory=list)  # (chunk id, title)
    problem: str = ""

    @property
    def tokens(self) -> int:
        return self.chars // 4

    @property
    def ok(self) -> bool:
        return not self.problem


def _place_in_repo(repo_root: Path, src: Path, copy_to: str) -> tuple[Path, bool]:
    """Path inside the repository; a file from outside is copied to `copy_to` (never
    overwriting a different file of the same name)."""
    try:
        src.relative_to(repo_root)
        return src, False
    except ValueError:
        pass
    dest_dir = repo_root / copy_to
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 2
    while dest.exists() and not filecmp.cmp(src, dest, shallow=False):
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    if not dest.exists():
        shutil.copy2(src, dest)
    return dest, True


def digest_file(
    repo_root: Path,
    path: Path,
    *,
    copy_to: str = DEFAULT_COPY_DIR,
    cfg: CognoiaConfig | None = None,
    outline_limit: int = 15,
) -> DigestReport:
    root = repo_root.resolve()
    cfg = cfg or load_config(root)
    src = path.expanduser().resolve()
    report = DigestReport(source=str(path))
    if not src.is_file():
        report.problem = "file not found"
        return report
    classified = classify_file(src.name)
    if classified is None:
        report.problem = f"unsupported file type `{src.suffix or src.name}` (supported: code, .md, .txt, .rst, .pdf, .sql, .ipynb, configs)"
        return report
    report.kind = classified[0]

    dest, report.copied = _place_in_repo(root, src, copy_to)
    rel = dest.relative_to(root).as_posix()
    report.rel_path = rel
    if load_ignore_spec(root, cfg).match_file(rel):
        report.problem = f"`{rel}` is ignored (.gitignore / .cognoiaignore / ignore_patterns); un-ignore it or use --copy-to"
        return report
    item = discover_single_file(root, rel, cfg)
    if item is None:
        limit = cfg.max_doc_bytes if report.kind == "doc" else cfg.max_file_bytes
        report.problem = f"over the size limit ({limit // 1_048_576} MiB; max_doc_bytes / max_file_bytes in .cognoia/config.toml)"
        return report

    branch = get_git_context(root).branch
    no_index = "this repository has no index yet: run `cognoia init` first"
    if not structure_db_path(root).is_file():
        report.problem = no_index
        return report
    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        if db.get_index_state(branch) is None:
            report.problem = no_index
            return report
        _, failed = store_items(db, branch, [item])
        if failed:
            report.problem = "extraction failed (see .cognoia/errors.log)"
            return report
        prefix = f"{branch}:{rel}::"
        rows = db.struct_conn.execute(
            "SELECT id, name, kind, start_line FROM code_nodes WHERE id LIKE ? ESCAPE '\\' ORDER BY start_line, id",
            (prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",),
        ).fetchall()
        chunk_ids = [r[0] for r in rows if r[2] != "file"]
        report.chunks = len(chunk_ids)
        report.chars = sum(len(db.node_content(cid)) for cid in chunk_ids)
        if chunk_ids:
            marks = ",".join("?" for _ in chunk_ids)
            report.linked_symbols = db.struct_conn.execute(
                f"SELECT COUNT(DISTINCT dst_id) FROM code_edges WHERE edge_type = 'DOCUMENTS' AND src_id IN ({marks})",
                chunk_ids,
            ).fetchone()[0]
        seen_titles: set[str] = set()
        for cid, name, kind, _ in rows:
            if kind == "file":
                continue
            title = name.split(" (")[0].split(" · p")[0]
            if title not in seen_titles:
                seen_titles.add(title)
                report.outline.append((cid.removeprefix(f"{branch}:"), name))
        if len(report.outline) < 2:  # no headings or bookmarks: list the first chunks instead
            report.outline = [(cid.removeprefix(f"{branch}:"), name) for cid, name, kind, _ in rows if kind != "file"]
        report.outline = report.outline[:outline_limit]

    if src.suffix.lower() == ".pdf":
        from cognoia.ast_engine.sql_docs import read_pdf_pages

        pages, _, problem = read_pdf_pages(dest)
        report.pages = len(pages)
        report.empty_pages = sum(1 for _, t in pages if not t)
        if problem:
            report.problem = problem
        elif pages and report.empty_pages == len(pages):
            report.problem = "no text layer (scanned PDF): OCR it first, e.g. `ocrmypdf in.pdf out.pdf`"
    elif report.chunks == 0 and not report.problem:
        report.problem = "no text found"
    return report
