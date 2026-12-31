"""Bubblewrap sandbox for the headless runner's agents and for the tests they leave (ADR-098).

A quest worktree isolates Git, not the computer: an agent that approves its own actions can read
the user's keys, edit other projects, or sign the board as somebody else (`quest approve --as`).
Inside this sandbox the system is read-only and the homes, other disks, `/run` (Docker's socket)
and `/tmp` are empty; what the job needs is mounted back:

- the worktree (writable for a runner, read-only for a reviewer), its `.git` file read-only;
- the repository's `.git`, `.venv` and `node_modules`, read-only. The rest of the main checkout,
  with the questboard and untracked files such as `.env`, is not there at all;
- the usual tool folders of the home, and the agent's own `read_dirs` / `write_dirs`.

What it does not do: an agent needs the network to reach its model, so it can still send away
what it can read. Tests get no network.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path

HIDDEN = ("/home", "/root", "/mnt", "/media", "/srv", "/run", "/tmp", "/var/tmp")
# Interpreters and tools commonly installed in the home; no credentials live in these.
TOOL_DIRS = (
    "~/.local/bin", "~/.local/share/uv", "~/.venvs", "~/.nvm", "~/.pyenv", "~/.bun/bin",
    "~/.deno/bin", "~/.cargo/bin", "~/.cargo/registry", "~/.rustup", "~/go",
)
REPO_DIRS = (".git", ".venv", "node_modules")
# API keys exported in the shell stay out: only these variables reach the agent.
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TERM", "TZ", "SHELL")


def available() -> bool:
    """Whether this machine has bubblewrap."""
    return shutil.which("bwrap") is not None


def clean_env(env: Mapping[str, str], extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """`env` cut down to ENV_KEEP, locale and COGNOIA_* names, plus the agent's own `env`."""
    kept = {k: v for k, v in env.items() if k in ENV_KEEP or k.startswith(("LC_", "COGNOIA_"))}
    return {**kept, **(extra or {})}


def _expand(paths: Iterable[str]) -> list[Path]:
    return [Path(os.path.abspath(os.path.expanduser(p))) for p in paths]


def wrap(
    argv: list[str],
    *,
    main: Path,
    worktree: Path,
    writable: bool,
    network: bool,
    read_dirs: Iterable[str] = (),
    write_dirs: Iterable[str] = (),
) -> list[str]:
    """`argv` run by bubblewrap in `worktree`, seeing only what the module docstring lists.

    Mounts apply in order: `read_dirs` come after `write_dirs`, so a file inside a writable
    folder (the agent's config) can be protected by naming it in `read_dirs`."""
    cmd = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--ro-bind", "/", "/",
           "--dev", "/dev", "--proc", "/proc"]
    if not network:
        cmd.append("--unshare-net")
    for d in HIDDEN:
        if Path(d).is_dir() and not Path(d).is_symlink():
            cmd += ["--tmpfs", d]
    cmd += ["--tmpfs", str(main), "--dir", str(Path.home())]
    resolv = Path("/etc/resolv.conf").resolve()
    if resolv.is_relative_to("/run"):
        cmd += ["--ro-bind-try", str(resolv), str(resolv)]
    for p in [*_expand(TOOL_DIRS), *(main / d for d in REPO_DIRS)]:
        cmd += ["--ro-bind-try", str(p), str(p)]
    cmd += ["--bind" if writable else "--ro-bind", str(worktree), str(worktree)]
    if (worktree / ".git").exists():  # rewriting it would point the runner's git elsewhere
        cmd += ["--ro-bind", str(worktree / ".git"), str(worktree / ".git")]
    for flag, paths in (("--bind", write_dirs), ("--ro-bind", read_dirs)):
        for p in _expand(paths):
            cmd += [flag, str(p), str(p)]
    return [*cmd, "--chdir", str(worktree), "--", *argv]
