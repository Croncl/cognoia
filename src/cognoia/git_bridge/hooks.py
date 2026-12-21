"""Install and manage incremental Git hooks (`post-commit`, `post-checkout`, `post-merge`).

Hooks go where Git looks for them: `core.hooksPath` when it is set, `.git/hooks` otherwise
(ADR-083). Git silently skips a hook that is not executable, and some filesystems (exFAT, FAT,
NTFS mounted on Linux) cannot store the execute bit, so `not_executable` tells callers when
the hooks they just installed will never run.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from cognoia.git_bridge.diff import open_repository

HOOK_NAMES = ("post-commit", "post-checkout", "post-merge")
START_MARKER = "# --- COGNOIA HOOK START ---"
END_MARKER = "# --- COGNOIA HOOK END ---"


NOEXEC_HINT = (
    "Git will skip them: this filesystem cannot mark files executable (exFAT, FAT or NTFS). "
    "Point Git at a hooks folder on another disk, then reinstall: "
    "git config core.hooksPath ~/.local/share/cognoia/hooks/<project> && cognoia hooks git install"
)


def _resolve_hooks_dir(repo_root: Path) -> Path:
    """The folder Git runs hooks from: `core.hooksPath` if set, else `<git dir>/hooks`.

    Like Git, a relative `core.hooksPath` is taken from the working tree root and `~` is expanded.
    """
    repo = open_repository(repo_root)
    if repo is None:
        raise RuntimeError(f"Not a git repository: {repo_root}")
    # pygit2.Config has no .get(), so test membership first.
    configured = repo.config["core.hooksPath"] if "core.hooksPath" in repo.config else ""  # noqa: SIM401
    if configured:
        hooks_dir = Path(configured).expanduser()
        if not hooks_dir.is_absolute():
            hooks_dir = Path(repo.workdir or repo_root) / hooks_dir
    else:
        hooks_dir = Path(repo.path) / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    return hooks_dir


def not_executable(paths: list[Path]) -> list[Path]:
    """The hooks among `paths` that Git will not run because they are not executable."""
    return [p for p in paths if not os.access(p, os.X_OK)]


def _hook_snippet(hook_name: str) -> str:
    extra = ""
    if hook_name == "post-commit":
        extra = (
            '\nif grep -q \'mode = "team"\' .cognoia/config.toml 2>/dev/null; then\n'
            "  cognoia sync export >/dev/null 2>&1 || true\n"
            "fi"
        )
    # Runs detached so git never waits on indexing (embedding can load a ~2 GB model).
    # A lock directory keeps a single indexer per repo: a hook that finds it busy exits,
    # and the running indexer loops until HEAD stops moving, so no commit is skipped.
    # A lock older than 2 hours is treated as left over from a killed run.
    return (
        f"{START_MARKER}\n"
        "if command -v cognoia >/dev/null 2>&1; then\n"
        "(\n"
        '  lock="$(git rev-parse --git-dir)/cognoia-index.lock"\n'
        '  find "$lock" -maxdepth 0 -mmin +120 -exec rmdir {} \\; 2>/dev/null\n'
        '  mkdir "$lock" 2>/dev/null || exit 0\n'
        "  trap 'rmdir \"$lock\"' EXIT\n"
        "  while :; do\n"
        '    head="$(git rev-parse HEAD 2>/dev/null)"\n'
        "    cognoia index --diff >/dev/null 2>&1 || true\n"
        '    [ "$(git rev-parse HEAD 2>/dev/null)" = "$head" ] && break\n'
        "  done"
        f"{extra}\n"
        ") >/dev/null 2>&1 &\n"
        "fi\n"
        f"{END_MARKER}\n"
    )


def _strip_managed_block(content: str) -> str:
    if START_MARKER not in content or END_MARKER not in content:
        return content
    before, _, rest = content.partition(START_MARKER)
    _, _, after = rest.partition(END_MARKER)
    cleaned = before.rstrip("\n") + "\n" + after.lstrip("\n")
    return cleaned.strip("\n") + "\n" if cleaned.strip() else ""


def install_git_hooks(repo_root: Path) -> list[Path]:
    """Install Cognoia incremental indexing blocks into Git hooks without clobbering existing hooks."""
    hooks_dir = _resolve_hooks_dir(repo_root)
    installed: list[Path] = []

    for name in HOOK_NAMES:
        hook_path = hooks_dir / name
        existing = hook_path.read_text(encoding="utf-8") if hook_path.exists() else ""
        stripped = _strip_managed_block(existing)

        if not stripped:
            new_content = "#!/usr/bin/env bash\n" + _hook_snippet(name)
        else:
            sep = "" if stripped.endswith("\n") else "\n"
            new_content = stripped + sep + _hook_snippet(name)

        hook_path.write_text(new_content, encoding="utf-8")
        mode = hook_path.stat().st_mode
        hook_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        installed.append(hook_path)

    return installed


def uninstall_git_hooks(repo_root: Path) -> list[Path]:
    """Remove Cognoia hook blocks while preserving user hook scripts."""
    hooks_dir = _resolve_hooks_dir(repo_root)
    touched: list[Path] = []

    for name in HOOK_NAMES:
        hook_path = hooks_dir / name
        if not hook_path.exists():
            continue
        existing = hook_path.read_text(encoding="utf-8")
        if START_MARKER not in existing:
            continue
        cleaned = _strip_managed_block(existing)
        if not cleaned or cleaned.strip() in ("#!/usr/bin/env bash", "#!/bin/sh"):
            hook_path.unlink()
        else:
            hook_path.write_text(cleaned, encoding="utf-8")
        touched.append(hook_path)

    return touched


def git_hooks_status(repo_root: Path) -> dict | None:
    """Where Git runs hooks and what state Cognoia's are in; None when not a Git repository.

    `installed`: hooks with the Cognoia block in the folder Git uses. `not_executable`: those
    Git will skip. `ignored`: Cognoia blocks left in `.git/hooks` while `core.hooksPath` points
    elsewhere, which Git never runs (ADR-083).
    """
    try:
        hooks_dir = _resolve_hooks_dir(repo_root)
    except RuntimeError:
        return None

    def with_block(folder: Path) -> list[Path]:
        out = []
        for name in HOOK_NAMES:
            p = folder / name
            if p.is_file() and START_MARKER in p.read_text(encoding="utf-8", errors="replace"):
                out.append(p)
        return out

    installed = with_block(hooks_dir)
    default_dir = Path(open_repository(repo_root).path) / "hooks"
    ignored = with_block(default_dir) if default_dir.resolve() != hooks_dir.resolve() else []
    return {
        "dir": hooks_dir,
        "installed": installed,
        "missing": [n for n in HOOK_NAMES if hooks_dir / n not in installed],
        "not_executable": not_executable(installed),
        "ignored": ignored,
    }
