"""Native Git bridge powered by pygit2 (libgit2)."""

from syngraph.git_bridge.diff import (
    GitContext,
    GitDiff,
    get_commit_diff,
    get_git_context,
    get_working_dirty_paths,
)
from syngraph.git_bridge.hooks import install_git_hooks, uninstall_git_hooks

__all__ = [
    "GitContext",
    "GitDiff",
    "get_commit_diff",
    "get_git_context",
    "get_working_dirty_paths",
    "install_git_hooks",
    "uninstall_git_hooks",
]
