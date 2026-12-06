"""Repository file discovery, ignore filtering, and language classification."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from syngraph.config import SynGraphConfig, load_config, load_ignore_spec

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


def discover_single_file(
    repo_root: Path,
    rel_path: str,
    cfg: SynGraphConfig | None = None,
) -> DiscoveredFile | None:
    """Classify and hash a single repository-relative path if valid and indexable."""
    active_cfg = cfg or load_config(repo_root)
    abs_path = repo_root / rel_path
    if not abs_path.is_file():
        return None
    classified = classify_file(rel_path)
    if classified is None:
        return None

    size = abs_path.stat().st_size
    if size > active_cfg.max_file_bytes:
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
    cfg: SynGraphConfig | None = None,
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
            if not spec.match_file(rel_d):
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
