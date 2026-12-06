"""Configuration management and ignore rules for SynGraph."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pathspec
import tomli_w

DEFAULT_IGNORE_PATTERNS: list[str] = [
    ".git/",
    ".syngraph/",
    ".venv/",
    "venv/",
    "node_modules/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "dist/",
    "build/",
    "*.pyc",
    "*.pyo",
    "*.so",
    "*.dylib",
    "*.dll",
    "*.db",
    "*.db-wal",
    "*.db-shm",
]


@dataclass
class SynGraphConfig:
    """Project-level SynGraph configuration stored in `.syngraph/config.toml`."""

    mode: str = "standard"  # "standard" | "light" | "team"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    use_vec: bool = True
    max_file_bytes: int = 1_048_576
    token_budget_session: int = 200
    token_budget_prompt: int = 300
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))

    @property
    def team_mode(self) -> bool:
        return self.mode == "team"

    @property
    def vec_enabled(self) -> bool:
        return self.use_vec and self.mode != "light"


def syngraph_dir(repo_root: Path) -> Path:
    return repo_root / ".syngraph"


def config_path(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "config.toml"


def structure_db_path(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "structure.db"


def memory_db_path(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "memory.db"


def memories_jsonl_path(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "memories.jsonl"


def memory_chunks_dir(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "chunks"


def load_config(repo_root: Path) -> SynGraphConfig:
    """Load `.syngraph/config.toml` if present, otherwise return defaults."""
    path = config_path(repo_root)
    if not path.exists():
        return SynGraphConfig()

    with path.open("rb") as f:
        raw = tomllib.load(f)

    defaults = SynGraphConfig()
    return SynGraphConfig(
        mode=str(raw.get("mode", defaults.mode)),
        embedding_model=str(raw.get("embedding_model", defaults.embedding_model)),
        embedding_dim=int(raw.get("embedding_dim", defaults.embedding_dim)),
        use_vec=bool(raw.get("use_vec", defaults.use_vec)),
        max_file_bytes=int(raw.get("max_file_bytes", defaults.max_file_bytes)),
        token_budget_session=int(raw.get("token_budget_session", defaults.token_budget_session)),
        token_budget_prompt=int(raw.get("token_budget_prompt", defaults.token_budget_prompt)),
        ignore_patterns=list(raw.get("ignore_patterns", defaults.ignore_patterns)),
    )


def save_config(repo_root: Path, cfg: SynGraphConfig) -> Path:
    """Persist configuration to `.syngraph/config.toml`."""
    sdir = syngraph_dir(repo_root)
    sdir.mkdir(parents=True, exist_ok=True)
    path = config_path(repo_root)
    with path.open("wb") as f:
        tomli_w.dump(asdict(cfg), f)
    return path


def load_ignore_spec(repo_root: Path, cfg: SynGraphConfig | None = None) -> pathspec.PathSpec:
    """Compile gitignore-style PathSpec from defaults, `.gitignore`, and `.syngraphignore`."""
    active_cfg = cfg or load_config(repo_root)
    lines: list[str] = list(active_cfg.ignore_patterns)

    for ignore_name in (".gitignore", ".syngraphignore"):
        ignore_file = repo_root / ignore_name
        if ignore_file.is_file():
            for raw_line in ignore_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = raw_line.strip()
                if stripped and not stripped.startswith("#"):
                    lines.append(stripped)

    return pathspec.PathSpec.from_lines("gitignore", lines)


def ensure_gitignore_entries(repo_root: Path) -> None:
    """Ensure `.syngraph/structure.db*` is ignored in `.gitignore`."""
    gitignore = repo_root / ".gitignore"
    marker = ".syngraph/structure.db"
    if gitignore.exists():
        content = gitignore.read_text(encoding="utf-8", errors="ignore")
        if marker in content:
            return
        prefix = "" if content.endswith("\n") or content == "" else "\n"
        gitignore.write_text(
            content
            + prefix
            + "\n# SynGraph rebuildable structural cache\n"
            + ".syngraph/structure.db\n"
            + ".syngraph/structure.db-wal\n"
            + ".syngraph/structure.db-shm\n",
            encoding="utf-8",
        )
    else:
        gitignore.write_text(
            "# SynGraph rebuildable structural cache\n"
            ".syngraph/structure.db\n"
            ".syngraph/structure.db-wal\n"
            ".syngraph/structure.db-shm\n",
            encoding="utf-8",
        )
