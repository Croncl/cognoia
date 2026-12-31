"""Configuration management and ignore rules for Cognoia."""

from __future__ import annotations

import os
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
class QuestAgent:
    """One headless agent of the questboard runner, picked by `cognoia quest run --to <name>`."""

    cmd: str
    # Its model's context window (0 = not set); not inherited from quest_context_tokens.
    context_tokens: int = 0
    # Shown on the board and in the viewer; taken from `-m`/`--model` in cmd when empty.
    model: str = ""
    # Runners with the same group never run at once on this machine, in any project (ADR-084),
    # e.g. "gpu" for every runner whose model runs locally. Empty: no limit.
    exclusive: str = ""
    # Cross review (ADR-098): who reviews what this runner did, names separated by commas;
    # empty: anyone, as before. A quest's own `reviewer` wins over this.
    reviewed_by: str = ""
    # What it may approve in `quest run --review`: "small" (within the limits below, on the
    # quest's targets, no existing test or project configuration touched) or "any".
    reviews: str = "small"
    review_max_files: int = 5
    review_max_lines: int = 200
    # Run it and the tests in bubblewrap: only the worktree and `write_dirs` are writable, the
    # home and other disks are hidden except `read_dirs`. Required for reviewing.
    sandbox: bool = False
    read_dirs: list[str] = field(default_factory=list)
    write_dirs: list[str] = field(default_factory=list)
    # Extra environment variables. Not for keys: those stay in the agent's own configuration.
    env: dict[str, str] = field(default_factory=dict)
    # Runner that takes over when this agent ends with an error (quota, bad model, crash), with
    # whatever was already done (ADR-099). Empty: the quest goes on as usual.
    fallback: str = ""
    timeout_min: int = 0  # 0: quest_timeout_min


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
    # Claude Code re-reads the whole conversation on every step: past this context size the user
    # is told that an unrelated task is cheaper in a new conversation (ADR-097). 0 turns it off.
    context_warn_tokens: int = 120_000
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    # Optional architecture layers, top (may use everything below) to bottom. Each layer is a
    # list of gitignore-style patterns; a file belongs to the first layer that matches it and
    # a use of a file in a higher layer is reported as a layer violation (viewer, diagram).
    layers: list[list[str]] = field(default_factory=list)
    # In a linked git worktree, use the main checkout's memory.db and trust list (ADR-072).
    worktree_shared_memory: bool = True
    # Questboard roles (ADR-073): agent name -> role, e.g. {"claude-code" = "lider"}. A quest
    # posted `to` a role can be claimed by any agent mapped to it.
    quest_roles: dict[str, str] = field(default_factory=dict)
    # Offer the `quest` MCP tool even before the board exists (it appears by itself once it does).
    questboard: bool = False
    # Headless runner (`cognoia quest run`, ADR-074): the agent CLI that does a quest in its own
    # worktree. `{prompt}` becomes the mission text as one argument, `{prompt_file}` the path of
    # a file holding it; with neither, the text goes to stdin. E.g. "qwen --yolo -p {prompt}".
    quest_agent_cmd: str = ""
    # Run in the quest's worktree after the agent; its exit code and tail go into the result.
    quest_test_cmd: str = ""
    quest_timeout_min: int = 30
    # Context window of the runner's model, in tokens (0 = not set). The prompt then gives
    # the size of each target file, tells the agent to read big files in slices and keeps
    # the graph context short: agent CLIs fill a 32k window fast (system prompt, tools, files).
    quest_context_tokens: int = 0
    # More runners by name (ADR-077): [quest_agents.codex] cmd = "codex exec ... -". `quest run
    # --to codex` uses this entry instead of quest_agent_cmd / quest_context_tokens.
    quest_agents: dict[str, QuestAgent] = field(default_factory=dict)
    # Machine-wide slot group of the default runner (quest_agent_cmd), as `exclusive` above.
    quest_exclusive: str = ""
    # Reviews the quests posted with --complex and those an automatic reviewer may not decide.
    quest_lead: str = "claude-code"
    # Cross review (ADR-099): off, the lead reviews what the headless runners do; on, each
    # runner's `reviewed_by` does.
    quest_cross_review: bool = False
    # Mission types of this project -> who does them, e.g. {codigo = "cline-local"}: `quest post
    # --type codigo`, or `to="codigo"`.
    quest_types: dict[str, str] = field(default_factory=dict)
    # Memories saved by these agents (COGNOIA_AGENT or MCP client name) start unverified and
    # wait for `cognoia memory review`, e.g. ["local"] for the headless runner (ADR-075).
    review_memories_from: list[str] = field(default_factory=list)
    # Agents `cognoia init` sets up in every project when they are missing (usually set in the
    # user config, ADR-087), e.g. ["claudecode", "codex", "qwen", "roo", "continue"].
    setup_agents: list[str] = field(default_factory=list)

    @property
    def team_mode(self) -> bool:
        """True when the project's mode is "team"."""
        return self.mode == "team"

    @property
    def vec_enabled(self) -> bool:
        """True when vector embeddings are enabled (use_vec and not light mode)."""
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


def main_worktree_root(repo_root: Path) -> Path | None:
    """Root of the main checkout when `repo_root` is a linked git worktree, else None.

    Reads files only (no `git` process): a linked worktree has a `.git` *file*
    (`gitdir: <common>/worktrees/<name>`) and that folder has a `commondir` file pointing at
    the shared `.git`. The main checkout is the parent of a common dir named `.git`; a bare
    repository has none.
    """
    dot_git = repo_root / ".git"
    if not dot_git.is_file():
        return None
    try:
        first = dot_git.read_text(encoding="utf-8").strip().splitlines()[0]
    except (OSError, IndexError):
        return None
    if not first.startswith("gitdir:"):
        return None
    gitdir = Path(first[len("gitdir:"):].strip())
    if not gitdir.is_absolute():
        gitdir = (repo_root / gitdir).resolve()
    commondir_file = gitdir / "commondir"
    if not commondir_file.is_file():
        return None  # a submodule also has a `.git` file, but no commondir
    try:
        common = Path(commondir_file.read_text(encoding="utf-8").strip())
    except OSError:
        return None
    if not common.is_absolute():
        common = (gitdir / common).resolve()
    if common.name != ".git":
        return None
    main = common.parent
    return None if main.resolve() == repo_root.resolve() else main


def shared_data_dir(repo_root: Path) -> Path:
    """Where the memories and the local trust list live (ADR-072).

    Every worktree of a repository shares the main checkout's `.cognoia/`, so a memory saved
    in one worktree reaches the agents of all the others; the graph, the config and
    `structure.db` stay per worktree, since each one holds its own branch. Falls back to the
    worktree's own folder when the main checkout was never initialized or the worktree's
    config sets `worktree_shared_memory = false`.
    """
    own = cognoia_dir(repo_root)
    if _DATA_DIR_OVERRIDES.get(repo_root.resolve()) is not None:
        return own
    main = main_worktree_root(repo_root)
    if main is None:
        return own
    main_dir = cognoia_dir(main)
    if not main_dir.is_dir() or not load_config(repo_root).worktree_shared_memory:
        return own
    return main_dir


def config_path(repo_root: Path) -> Path:
    """Path to the project's `.cognoia/config.toml`."""
    return cognoia_dir(repo_root) / "config.toml"


def structure_db_path(repo_root: Path) -> Path:
    """Path to the project's `.cognoia/structure.db` (AST graph cache)."""
    return cognoia_dir(repo_root) / "structure.db"


def memory_db_path(repo_root: Path) -> Path:
    """Path to the shared `memory.db` (main checkout's `.cognoia/` in linked worktrees)."""
    return shared_data_dir(repo_root) / "memory.db"


def memories_jsonl_path(repo_root: Path) -> Path:
    """Path to the project's `.cognoia/memories.jsonl` (JSONL export of memories)."""
    return cognoia_dir(repo_root) / "memories.jsonl"


def memory_chunks_dir(repo_root: Path) -> Path:
    """Path to the project's `.cognoia/chunks/` directory (incremental gzip memory exports)."""
    return cognoia_dir(repo_root) / "chunks"


# Keys the user config (~/.config/cognoia/config.toml) may set for every project (ADR-087): they
# describe this machine (its agents, models and GPU), not a project. Tables merge by name.
USER_KEYS = (
    "questboard", "quest_agent_cmd", "quest_timeout_min", "quest_context_tokens", "quest_exclusive",
    "quest_lead", "quest_cross_review",
    "review_memories_from", "setup_agents", "quest_roles", "quest_agents",
)
_MERGED_TABLES = ("quest_roles", "quest_agents")


def _without_default_machine_keys(raw: dict) -> dict:
    """Drop USER_KEYS still at their built-in default. Versions before ADR-087 wrote every key, so a
    project file says `questboard = false` and `quest_agent_cmd = ""` without anyone choosing it,
    and that would hide the user config. A machine key only counts in a project when it differs."""
    defaults = asdict(CognoiaConfig())
    return {k: v for k, v in raw.items()
            if not (k in USER_KEYS and (v == defaults.get(k) or v in ({}, [])))}


def user_config_path() -> Path:
    """`$COGNOIA_USER_CONFIG`, else `<XDG config dir>/cognoia/config.toml`."""
    if os.environ.get("COGNOIA_USER_CONFIG"):
        return Path(os.environ["COGNOIA_USER_CONFIG"]).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "cognoia" / "config.toml"


def load_user_config() -> dict:
    """The machine-wide settings of the user config, limited to USER_KEYS; {} when absent or invalid."""
    try:
        with user_config_path().open("rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return {k: v for k, v in raw.items() if k in USER_KEYS}


def _with_user_defaults(project: dict, user: dict) -> tuple[dict, dict[str, object]]:
    """Project settings over user settings. Returns the merged raw config and what came only
    from the user config ({key: True} or {table: names}), so saving leaves it out."""
    merged = dict(project)
    inherited: dict[str, object] = {}
    for key, value in user.items():
        if key in _MERGED_TABLES and isinstance(value, dict):
            own = project.get(key) if isinstance(project.get(key), dict) else {}
            merged[key] = {**value, **own}
            names = set(value) - set(own)
            if names:
                inherited[key] = names
        elif key not in project:
            merged[key] = value
            inherited[key] = True
    return merged, inherited


def load_config(repo_root: Path) -> CognoiaConfig:
    """Load `.cognoia/config.toml` over the user config's machine-wide settings (ADR-087)."""
    path = config_path(repo_root)
    project: dict = {}
    if path.exists():
        with path.open("rb") as f:
            project = _without_default_machine_keys(tomllib.load(f))
    raw, inherited = _with_user_defaults(project, load_user_config())
    cfg = _config_from_raw(raw)
    cfg._inherited = inherited  # type: ignore[attr-defined]  # read by save_config
    return cfg


def _config_from_raw(raw: dict) -> CognoiaConfig:
    """A CognoiaConfig from parsed TOML, with defaults for missing keys."""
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
        context_warn_tokens=int(raw.get("context_warn_tokens", defaults.context_warn_tokens)),
        ignore_patterns=list(raw.get("ignore_patterns", defaults.ignore_patterns)),
        layers=_parse_layers(raw.get("layers", [])),
        worktree_shared_memory=bool(raw.get("worktree_shared_memory", defaults.worktree_shared_memory)),
        questboard=bool(raw.get("questboard", defaults.questboard)),
        quest_agent_cmd=str(raw.get("quest_agent_cmd", defaults.quest_agent_cmd)),
        quest_test_cmd=str(raw.get("quest_test_cmd", defaults.quest_test_cmd)),
        quest_timeout_min=int(raw.get("quest_timeout_min", defaults.quest_timeout_min)),
        quest_context_tokens=int(raw.get("quest_context_tokens", defaults.quest_context_tokens)),
        quest_exclusive=str(raw.get("quest_exclusive", defaults.quest_exclusive)),
        quest_lead=str(raw.get("quest_lead", "")).strip() or defaults.quest_lead,
        quest_cross_review=bool(raw.get("quest_cross_review", defaults.quest_cross_review)),
        quest_types=_str_dict(raw.get("quest_types")),
        review_memories_from=[str(a) for a in raw.get("review_memories_from", [])]
        if isinstance(raw.get("review_memories_from"), list)
        else [],
        setup_agents=[str(a) for a in raw.get("setup_agents", [])]
        if isinstance(raw.get("setup_agents"), list)
        else [],
        quest_roles={str(k): str(v) for k, v in (raw.get("quest_roles") or {}).items()}
        if isinstance(raw.get("quest_roles"), dict)
        else {},
        quest_agents=_parse_quest_agents(raw.get("quest_agents")),
    )


def _str_list(raw: object) -> list[str]:
    return [str(v) for v in raw] if isinstance(raw, list) else []


def _str_dict(raw: object) -> dict[str, str]:
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def _parse_quest_agents(raw: object) -> dict[str, QuestAgent]:
    """`[quest_agents.<name>]` tables; a bare string is taken as the command."""
    if not isinstance(raw, dict):
        return {}
    agents: dict[str, QuestAgent] = {}
    for name, entry in raw.items():
        if isinstance(entry, str):
            entry = {"cmd": entry}
        if isinstance(entry, dict) and str(entry.get("cmd", "")).strip():
            agents[str(name)] = QuestAgent(cmd=str(entry["cmd"]),
                                           context_tokens=int(entry.get("context_tokens", 0)),
                                           model=str(entry.get("model", "")),
                                           exclusive=str(entry.get("exclusive", "")),
                                           reviewed_by=str(entry.get("reviewed_by", "")),
                                           reviews="any" if entry.get("reviews") == "any" else "small",
                                           review_max_files=int(entry.get("review_max_files", 5)),
                                           review_max_lines=int(entry.get("review_max_lines", 200)),
                                           sandbox=bool(entry.get("sandbox", False)),
                                           read_dirs=_str_list(entry.get("read_dirs")),
                                           write_dirs=_str_list(entry.get("write_dirs")),
                                           env=_str_dict(entry.get("env")),
                                           fallback=str(entry.get("fallback", "")),
                                           timeout_min=int(entry.get("timeout_min", 0)))
    return agents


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
    data = asdict(cfg)
    # What came from the user config stays there: copying it would freeze it in the project.
    for key, what in getattr(cfg, "_inherited", {}).items():
        if what is True:
            data.pop(key, None)
        elif isinstance(data.get(key), dict):
            for name in what:  # type: ignore[union-attr]
                data[key].pop(name, None)
            if not data[key]:
                data.pop(key)
    data = _without_default_machine_keys(data)
    if not data.get("quest_types"):
        data.pop("quest_types", None)
    with path.open("wb") as f:
        tomli_w.dump(data, f)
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
    ".cognoia/memory.db-wal",  # memory.db is committed; its WAL/SHM frames are local
    ".cognoia/memory.db-shm",
    ".cognoia/quests.db",  # questboard: local coordination, changes every minute (ADR-073)
    ".cognoia/quests.db-wal",
    ".cognoia/quests.db-shm",
    ".cognoia/worktrees/",  # one git worktree per quest of the headless runner (ADR-074)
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
