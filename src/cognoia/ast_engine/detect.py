"""Repository file discovery, ignore filtering, and language classification."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from cognoia.config import CognoiaConfig, load_config, load_ignore_spec

CODE_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".cs": "c_sharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".scala": "scala",
    ".lua": "lua",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".r": "r",
    ".R": "r",
    ".jl": "julia",
    ".dart": "dart",
    ".ex": "elixir",
    ".exs": "elixir",
    ".hs": "haskell",
    ".zig": "zig",
    ".css": "css",
    ".html": "html",
}

DOC_EXTENSIONS = {".md", ".markdown", ".rst", ".txt", ".pdf"}
SCHEMA_EXTENSIONS = {".sql"}
CONFIG_EXTENSIONS = {".toml", ".yaml", ".yml", ".json", ".ini"}
NOTEBOOK_EXTENSIONS = {".ipynb"}


@dataclass
class DiscoveredFile:
    rel_path: str
    abs_path: Path
    kind: str  # 'code' | 'doc' | 'schema' | 'config' | 'notebook'
    language: str | None
    file_hash: str


def compute_sha256_bytes(data: bytes) -> str:
    """Hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def classify_file(rel_path: str) -> tuple[str, str | None] | None:
    """Return `(kind, language)` for supported extensions, or None to skip."""
    suffix = Path(rel_path).suffix
    lower_suffix = suffix.lower()

    if suffix in CODE_EXTENSIONS:
        return ("code", CODE_EXTENSIONS[suffix])
    if lower_suffix in CODE_EXTENSIONS:
        return ("code", CODE_EXTENSIONS[lower_suffix])
    if lower_suffix in NOTEBOOK_EXTENSIONS:
        return ("notebook", "python")
    if lower_suffix in SCHEMA_EXTENSIONS:
        return ("schema", "sql")
    if lower_suffix in DOC_EXTENSIONS:
        return ("doc", None)
    if lower_suffix in CONFIG_EXTENSIONS:
        return ("config", lower_suffix.lstrip("."))
    return None


def _is_binary(sample: bytes) -> bool:
    return b"\x00" in sample


NOTEBOOK_HARD_LIMIT_BYTES = 100 * 1024 * 1024


def _notebook_source_fits(path: Path, size: int, max_bytes: int) -> bool:
    """Notebooks are judged by their cell sources, not by outputs (plots, tables, HTML).

    A 1.5 MB notebook is usually a few KB of code plus embedded images; skipping it hid
    every call made from it (and made helpers used only there look unused).
    """
    if size > NOTEBOOK_HARD_LIMIT_BYTES:
        return False
    try:
        nb = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        source = sum(
            len("".join(c.get("source", [])) if isinstance(c.get("source"), list) else str(c.get("source", "")))
            for c in nb.get("cells", [])
        )
    except (OSError, ValueError, AttributeError):
        return False
    return source <= max_bytes


def in_nested_repo(repo_root: Path, rel_path: str, cache: dict[Path, bool] | None = None) -> bool:
    """True when `rel_path` lies in another repository or git worktree inside `repo_root`.

    A folder below the root that has its own `.git` (directory, or file for a worktree, as in
    `.claude/worktrees/<name>`) is a separate checkout: indexing it duplicates every symbol
    with an old copy.
    """
    cache = {} if cache is None else cache
    parent = Path(rel_path).parent
    seen: list[Path] = []
    found = False
    while parent != Path(".") and parent != parent.parent:
        if parent in cache:
            found = cache[parent]
            break
        seen.append(parent)
        if (repo_root / parent / ".git").exists():
            found = True
            break
        parent = parent.parent
    for d in seen:
        cache[d] = found
    return found


def discover_single_file(
    repo_root: Path,
    rel_path: str,
    cfg: CognoiaConfig | None = None,
) -> DiscoveredFile | None:
    """Classify and hash a single repository-relative path if valid and indexable."""
    active_cfg = cfg or load_config(repo_root)
    abs_path = repo_root / rel_path
    if not abs_path.is_file() or in_nested_repo(repo_root, rel_path):
        return None
    classified = classify_file(rel_path)
    if classified is None:
        return None

    size = abs_path.stat().st_size
    limit = active_cfg.max_doc_bytes if classified[0] == "doc" else active_cfg.max_file_bytes
    if size > limit and not (
        classified[0] == "notebook" and _notebook_source_fits(abs_path, size, active_cfg.max_file_bytes)
    ):
        return None

    raw = abs_path.read_bytes()
    if classified[0] != "doc" and _is_binary(raw[:4096]):
        return None

    return DiscoveredFile(
        rel_path=rel_path.replace("\\", "/"),
        abs_path=abs_path,
        kind=classified[0],
        language=classified[1],
        file_hash=compute_sha256_bytes(raw),
    )


def discover_files(
    repo_root: Path,
    cfg: CognoiaConfig | None = None,
) -> list[DiscoveredFile]:
    """Walk `repo_root` respecting ignore rules and return classified files."""
    active_cfg = cfg or load_config(repo_root)
    spec = load_ignore_spec(repo_root, active_cfg)
    discovered: list[DiscoveredFile] = []

    for dirpath, dirnames, filenames in os.walk(repo_root):
        rel_dir = Path(dirpath).relative_to(repo_root)
        # Prune ignored directories early
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            rel_d = (rel_dir / d).as_posix() + "/"
            if not spec.match_file(rel_d) and not (Path(dirpath) / d / ".git").exists():
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            rel_file = (rel_dir / fname).as_posix().removeprefix("./")
            if spec.match_file(rel_file):
                continue
            item = discover_single_file(repo_root, rel_file, active_cfg)
            if item is not None:
                discovered.append(item)

    return discovered
