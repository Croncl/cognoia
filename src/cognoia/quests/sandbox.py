"""Bubblewrap sandbox for the headless runner's agents and for the tests they leave (ADR-098).

A quest worktree isolates Git, not the computer: an agent that approves its own actions can read
the user's keys, edit other projects, or sign the board as somebody else (`quest approve --as`).
Inside this sandbox the system is read-only and the homes, other disks, `/run` (Docker's socket)
and `/tmp` are empty; what the job needs is mounted back:

- the worktree (writable for a runner, read-only for a reviewer), its `.git` file read-only;
- the repository's `.git`, `.venv` and `node_modules`, read-only. The rest of the main checkout,
  with the questboard and untracked files such as `.env`, is not there at all;
- the usual tool folders of the home, and the agent's own `read_dirs` / `write_dirs`;
- what the program to run needs to start: the `bin` folders along its links and its interpreter's,
  and its `node_modules` (`npm -g` and Node unpacked in the home live outside the usual folders).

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


def _interpreter(program: Path) -> str | None:
    """The interpreter of a script: `node` of `#!/usr/bin/env node`, or the path of the shebang."""
    try:
        with program.open("rb") as file:
            line = file.readline(256)
    except OSError:
        return None
    words = line[2:].decode(errors="replace").split() if line.startswith(b"#!") else []
    if words and Path(words[0]).name == "env":
        words = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    return words[0] if words else None


def program_dirs(program: str, main: Path) -> list[Path]:
    """The folders `program` needs to start, when the home or `/tmp` hides them.

    Only folders named `bin` or `node_modules`, never one inside or above the main checkout: a
    program in some other folder of the home still has to be named in `read_dirs`."""
    found: list[Path] = []
    seen: set[Path] = set()
    todo: list[str] = [program]
    while todo:
        name = shutil.which(todo.pop())
        if name is None or not os.path.isabs(name):
            continue
        path = Path(os.path.abspath(name))
        while path not in seen:
            seen.add(path)
            modules = next((p for p in reversed(path.parents) if p.name == "node_modules"), None)
            found += [d for d in (modules, path.parent) if d is not None and d.name in ("bin", "node_modules")]
            if not path.is_symlink():
                if interpreter := _interpreter(path):
                    todo.append(interpreter)
                break
            path = Path(os.path.normpath(path.parent / os.readlink(path)))
    main = main.resolve()
    return [d for d in dict.fromkeys(found)
            if not (d.resolve().is_relative_to(main) or main.is_relative_to(d.resolve()))
            and any(d.is_relative_to(hidden) for hidden in HIDDEN)]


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
    tools = [*_expand(TOOL_DIRS), *program_dirs(argv[0], main)]
    for p in [*tools, *(main / d for d in REPO_DIRS)]:
        cmd += ["--ro-bind-try", str(p), str(p)]
    cmd += ["--bind" if writable else "--ro-bind", str(worktree), str(worktree)]
    if (worktree / ".git").exists():  # rewriting it would point the runner's git elsewhere
        cmd += ["--ro-bind", str(worktree / ".git"), str(worktree / ".git")]
    for flag, paths in (("--bind", write_dirs), ("--ro-bind", read_dirs)):
        for p in _expand(paths):
            cmd += [flag, str(p), str(p)]
    return [*cmd, "--chdir", str(worktree), "--", *argv]
