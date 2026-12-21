"""`cognoia upgrade`: update the command, then every Cognoia project on this machine (ADR-085).

Two steps, each optional:

1. **The command.** Read how uv installed it (`uv-receipt.toml`): an editable install from a
   checkout is updated with `git pull --ff-only` there plus `uv tool install --force -e` (new
   dependencies); a git or package install is reinstalled from GitHub. The installed extras
   are kept.
2. **The projects.** Each project is refreshed by running the *new* `cognoia init` in it
   (ADR-026 makes init the single update point): config and memories are kept, the index is
   updated, skills/MCP/hooks of the agents already set up are rewritten. No agent is added,
   and Git hooks are reinstalled only where they were installed.

Projects are found in a machine-wide registry that `cognoia init` fills, plus folders
scanned with `--scan` (projects set up before the registry existed).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_URL = "https://github.com/Croncl/cognoia"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "worktrees", ".cache"}


@dataclass
class ToolInstall:
    """How uv installed the `cognoia` command."""

    kind: str  # editable | git | package | unknown
    location: str = ""  # checkout path (editable) or git URL
    extras: list[str] = field(default_factory=list)


def _uv_tool_dir() -> Path:
    if os.environ.get("UV_TOOL_DIR"):
        return Path(os.environ["UV_TOOL_DIR"])
    try:
        out = subprocess.run(["uv", "tool", "dir"], capture_output=True, text=True, timeout=30, check=True)
        return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return Path(base) / "uv" / "tools"


def installed_tool(receipt: Path | None = None) -> ToolInstall:
    """Read `uv-receipt.toml` of the cognoia tool; kind `unknown` when it is not a uv tool."""
    path = receipt or _uv_tool_dir() / "cognoia" / "uv-receipt.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return ToolInstall("unknown")
    for req in data.get("tool", {}).get("requirements", []):
        if req.get("name") != "cognoia":
            continue
        extras = [str(e) for e in req.get("extras", [])]
        if req.get("editable"):
            return ToolInstall("editable", str(req["editable"]), extras)
        if req.get("git"):
            return ToolInstall("git", str(req["git"]).split("?")[0].split("#")[0], extras)
        return ToolInstall("package", "", extras)
    return ToolInstall("unknown")


def _with_extras(target: str, extras: list[str]) -> str:
    return f"{target}[{','.join(extras)}]" if extras else target


def tool_steps(install: ToolInstall, *, source: str = "auto", url: str = REPO_URL) -> list[list[str]]:
    """Commands that update the command. `source`: auto (as installed), local or github."""
    if source not in ("auto", "local", "github"):
        raise ValueError("source must be auto, local or github")
    if source == "local" and install.kind != "editable":
        raise ValueError("--source local needs an editable install (uv tool install -e <checkout>)")
    if install.kind == "editable" and source in ("auto", "local"):
        checkout = install.location
        return [
            ["git", "-C", checkout, "pull", "--ff-only"],
            ["uv", "tool", "install", "--force", "-e", _with_extras(checkout, install.extras)],
        ]
    git_url = install.location if install.kind == "git" and source == "auto" else url
    return [["uv", "tool", "install", "--force", f"{_with_extras('cognoia', install.extras)} @ git+{git_url}"]]


def projects_file() -> Path:
    """`$COGNOIA_PROJECTS_FILE`, else `<XDG data dir>/cognoia/projects.json`."""
    if os.environ.get("COGNOIA_PROJECTS_FILE"):
        return Path(os.environ["COGNOIA_PROJECTS_FILE"])
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "cognoia" / "projects.json"


def _is_project(root: Path) -> bool:
    return (root / ".cognoia" / "config.toml").is_file()


def known_projects() -> list[Path]:
    """Registered projects that still have a `.cognoia/config.toml`."""
    try:
        roots = json.loads(projects_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [Path(r) for r in roots if isinstance(r, str) and _is_project(Path(r))]


def register_project(root: Path) -> None:
    """Remember `root` for `cognoia upgrade` (called by `cognoia init`)."""
    path = projects_file()
    roots = {str(p) for p in known_projects()} | {str(root.resolve())}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(roots), indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def scan_projects(folders: list[Path], *, depth: int = 3) -> list[Path]:
    """Cognoia projects under `folders`, up to `depth` levels down (worktrees and venvs skipped)."""
    found: list[Path] = []

    def walk(folder: Path, level: int) -> None:
        if _is_project(folder):
            found.append(folder.resolve())
        if level >= depth:
            return
        try:
            children = sorted(p for p in folder.iterdir() if p.is_dir() and not p.is_symlink())
        except OSError:
            return
        for child in children:
            if child.name not in SKIP_DIRS:
                walk(child, level + 1)

    for f in folders:
        walk(f.expanduser(), 0)
    return found


def project_step(root: Path, cognoia_cmd: str) -> list[str]:
    """`cognoia init` for one project, keeping its agents and its choice about Git hooks."""
    from cognoia.git_bridge.hooks import git_hooks_status

    status = git_hooks_status(root)
    hooks = "--git-hooks" if status and status["installed"] else "--no-git-hooks"
    return [cognoia_cmd, "init", "--path", str(root), "--agent", "none", hooks]


def cognoia_command() -> str:
    """The `cognoia` on PATH (the freshly installed one), not this running process."""
    return shutil.which("cognoia") or "cognoia"


def forget_project(root: Path) -> None:
    """Drop `root` from the registry (called by `cognoia uninstall`)."""
    path = projects_file()
    if not path.is_file():
        return
    roots = [str(p) for p in known_projects() if p.resolve() != root.resolve()]
    path.write_text(json.dumps(sorted(roots), indent=1) + "\n", encoding="utf-8")
