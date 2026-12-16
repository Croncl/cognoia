"""Configuration management and ignore rules for Cognoia."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pathspec
import tomli_w

DEFAULT_IGNORE_PATTERNS: list[str] = [
    ".git/",
    ".cognoia/",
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
class CognoiaConfig:
    """Project-level Cognoia configuration stored in `.cognoia/config.toml`."""

    mode: str = "standard"  # "standard" | "light" | "team"
    embedding_model: str = "BAAI/bge-m3"
    # How BGE-M3 runs: "flagembedding" (torch), "onnx" (int8, ONNX Runtime, no torch) or "auto"
    # (the one installed, preferring FlagEmbedding: ONNX loses ~2 points of hit@6). Switching
    # re-encodes every vector; until then search runs lexical-only (ADR-067).
    embedding_backend: str = "auto"
    embedding_dim: int = 1024
    use_vec: bool = True
    max_file_bytes: int = 1_048_576
    # Documents (PDF, Markdown, text) are cut into chunks (ADR-044), so their size is not a
    # reason to skip them: a 20 MB PDF is mostly images around a few hundred KB of text.
    max_doc_bytes: int = 64 * 1_048_576
    token_budget_session: int = 200
    token_budget_prompt: int = 300
    # Default size cap of a `query_brain` / `inspect_context` answer (~4 chars per token).
    token_budget_tool: int = 800
    # Prompt recall injects a hit only if it covers this share of the prompt's content words
    # (counted up to 4 words; a symbol named in the prompt always counts as 1.0).
    recall_min_score: float = 0.6
    # How the PreToolUse guard reacts to code exploration before the graph was consulted:
    # "deny_once" refuses the first such command of a session with instructions (advice alone
    # was ignored in real use), "advise" only suggests, "off" disables the guard.
    guard_mode: str = "advise"
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    # Optional architecture layers, top (may use everything below) to bottom. Each layer is a
    # list of gitignore-style patterns; a file belongs to the first layer that matches it and
    # a use of a file in a higher layer is reported as a layer violation (viewer, diagram).
    layers: list[list[str]] = field(default_factory=list)

    @property
    def team_mode(self) -> bool:
        return self.mode == "team"

    @property
    def vec_enabled(self) -> bool:
        return self.use_vec and self.mode != "light"


LEGACY_DATA_DIR = ".syngraph"  # name before the rename to Cognoia


# Ingested external sources keep their data outside the tree they index (ADR-054): the tree
# may be a folder the user does not want written to. `cognoia.sources` registers it here.
_DATA_DIR_OVERRIDES: dict[Path, Path] = {}


def register_data_dir(repo_root: Path, data_dir: Path) -> None:
    """Keep the Cognoia data of `repo_root` in `data_dir` instead of `repo_root/.cognoia`."""
    _DATA_DIR_OVERRIDES[repo_root.resolve()] = data_dir


def cognoia_dir(repo_root: Path) -> Path:
    """`.cognoia/`; falls back to a legacy `.syngraph/` until it is migrated."""
    if _DATA_DIR_OVERRIDES:
        override = _DATA_DIR_OVERRIDES.get(repo_root.resolve())
        if override is not None:
            return override
    current = repo_root / ".cognoia"
    legacy = repo_root / LEGACY_DATA_DIR
    if not current.exists() and legacy.is_dir():
        return legacy
    return current


def config_path(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "config.toml"


def structure_db_path(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "structure.db"


def memory_db_path(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "memory.db"


def memories_jsonl_path(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "memories.jsonl"


def memory_chunks_dir(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "chunks"


def load_config(repo_root: Path) -> CognoiaConfig:
    """Load `.cognoia/config.toml` if present, otherwise return defaults."""
    path = config_path(repo_root)
    if not path.exists():
        return CognoiaConfig()

    with path.open("rb") as f:
        raw = tomllib.load(f)

    defaults = CognoiaConfig()
    return CognoiaConfig(
        mode=str(raw.get("mode", defaults.mode)),
        embedding_model=str(raw.get("embedding_model", defaults.embedding_model)),
        embedding_backend=str(raw.get("embedding_backend", defaults.embedding_backend)),
        embedding_dim=int(raw.get("embedding_dim", defaults.embedding_dim)),
        use_vec=bool(raw.get("use_vec", defaults.use_vec)),
        max_file_bytes=int(raw.get("max_file_bytes", defaults.max_file_bytes)),
        max_doc_bytes=int(raw.get("max_doc_bytes", defaults.max_doc_bytes)),
        token_budget_session=int(raw.get("token_budget_session", defaults.token_budget_session)),
        token_budget_prompt=int(raw.get("token_budget_prompt", defaults.token_budget_prompt)),
        token_budget_tool=int(raw.get("token_budget_tool", defaults.token_budget_tool)),
        recall_min_score=float(raw.get("recall_min_score", defaults.recall_min_score)),
        guard_mode=str(raw.get("guard_mode", defaults.guard_mode)),
        ignore_patterns=list(raw.get("ignore_patterns", defaults.ignore_patterns)),
        layers=_parse_layers(raw.get("layers", [])),
    )


def _parse_layers(raw: object) -> list[list[str]]:
    """`layers = [["src/app/cli.py", "src/app/api/"], "src/core/ src/db/"]`: lists or space-separated strings."""
    if not isinstance(raw, list):
        return []
    out: list[list[str]] = []
    for layer in raw:
        patterns = layer.split() if isinstance(layer, str) else [str(p) for p in layer] if isinstance(layer, list) else []
        if patterns:
            out.append(patterns)
    return out


def save_config(repo_root: Path, cfg: CognoiaConfig) -> Path:
    """Persist configuration to `.cognoia/config.toml`."""
    sdir = cognoia_dir(repo_root)
    sdir.mkdir(parents=True, exist_ok=True)
    path = config_path(repo_root)
    with path.open("wb") as f:
        tomli_w.dump(asdict(cfg), f)
    return path


def load_ignore_spec(repo_root: Path, cfg: CognoiaConfig | None = None) -> pathspec.PathSpec:
    """Compile gitignore-style PathSpec from defaults, `.gitignore`, and `.cognoiaignore`."""
    active_cfg = cfg or load_config(repo_root)
    lines: list[str] = list(active_cfg.ignore_patterns)

    for ignore_name in (".gitignore", ".cognoiaignore"):
        ignore_file = repo_root / ignore_name
        if ignore_file.is_file():
            for raw_line in ignore_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = raw_line.strip()
                if stripped and not stripped.startswith("#"):
                    lines.append(stripped)

    return pathspec.PathSpec.from_lines("gitignore", lines)


GITIGNORE_COMMENT = "# Cognoia local files (rebuildable cache, local trust store)"
_LEGACY_GITIGNORE_COMMENT = "# Cognoia rebuildable structural cache"
GITIGNORE_ENTRIES = (
    ".cognoia/structure.db",
    ".cognoia/structure.db-wal",
    ".cognoia/structure.db-shm",
    ".cognoia/trust.json",
    ".cognoia/session_state.json",  # per-session hook state, never shared
)


def remove_gitignore_entries(repo_root: Path) -> bool:
    """Drop the `.cognoia/...` lines (and their comment) that `init` added to `.gitignore`."""
    gitignore = repo_root / ".gitignore"
    if not gitignore.is_file():
        return False
    lines = gitignore.read_text(encoding="utf-8", errors="ignore").splitlines()
    kept = [
        ln
        for ln in lines
        if not ln.strip().startswith(".cognoia/")
        and ln.strip() not in (GITIGNORE_COMMENT, _LEGACY_GITIGNORE_COMMENT)
    ]
    if kept == lines:
        return False
    while kept and not kept[-1].strip():
        kept.pop()
    if kept:
        gitignore.write_text("\n".join(kept) + "\n", encoding="utf-8")
    else:
        gitignore.unlink()
    return True


def ensure_gitignore_entries(repo_root: Path) -> None:
    """Ensure the local-only files under `.cognoia/` are ignored by Git.

    Missing lines are appended individually, so projects initialized by older versions
    also receive new entries (e.g. the local trust store).
    """
    gitignore = repo_root / ".gitignore"
    content = gitignore.read_text(encoding="utf-8", errors="ignore") if gitignore.exists() else ""
    present = {ln.strip() for ln in content.splitlines()}
    missing = [e for e in GITIGNORE_ENTRIES if e not in present]
    if not missing:
        return
    has_comment = GITIGNORE_COMMENT in present or _LEGACY_GITIGNORE_COMMENT in present
    block = ([] if has_comment else [GITIGNORE_COMMENT]) + missing
    prefix = "" if not content or content.endswith("\n") else "\n"
    sep = "\n" if content.strip() and not has_comment else ""
    gitignore.write_text(content + prefix + sep + "\n".join(block) + "\n", encoding="utf-8")
