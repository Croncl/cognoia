"""Git repository inspection and incremental diff via pygit2."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pygit2


@dataclass
class GitContext:
    """Current git repository state (path, branch, HEAD SHA, and git directory)."""
    repo_root: Path
    branch: str
    head_sha: str
    is_git: bool
    git_dir: Path | None = None


@dataclass
class GitDiff:
    """File-level delta between two commits (added, modified, deleted)."""
    added: set[str] = field(default_factory=set)
    modified: set[str] = field(default_factory=set)
    deleted: set[str] = field(default_factory=set)


def open_repository(path: Path) -> pygit2.Repository | None:
    """Discover and open a pygit2 Repository from `path`, or return None."""
    discovered = pygit2.discover_repository(str(path))
    if not discovered:
        return None
    return pygit2.Repository(discovered)


def list_known_branches(repo_root: Path) -> set[str] | None:
    """Names of local branches plus remote-tracking ones (without the `origin/` prefix).

    Returns None outside a Git repository, meaning "unknown: do not prune anything".
    """
    repo = open_repository(repo_root)
    if repo is None:
        return None
    names = set(repo.branches.local)
    for remote_name in repo.branches.remote:
        _, _, short = remote_name.partition("/")
        if short and short != "HEAD":
            names.add(short)
    return names


def get_git_context(repo_root: Path) -> GitContext:
    """Return current branch, HEAD commit SHA, and repository paths."""
    repo = open_repository(repo_root)
    if repo is None:
        return GitContext(
            repo_root=repo_root.resolve(),
            branch="local",
            head_sha="NO_GIT",
            is_git=False,
        )

    workdir = Path(repo.workdir).resolve() if repo.workdir else repo_root.resolve()
    git_dir = Path(repo.path).resolve()

    if repo.head_is_unborn:
        try:
            ref_name = repo.lookup_reference("HEAD").target
            branch = str(ref_name).removeprefix("refs/heads/")
        except (pygit2.GitError, KeyError, AttributeError):
            branch = "main"
        return GitContext(
            repo_root=workdir,
            branch=branch,
            head_sha="UNBORN",
            is_git=True,
            git_dir=git_dir,
        )

    head = repo.head
    head_sha = str(head.target)
    branch = "detached" if repo.head_is_detached else head.shorthand
    return GitContext(
        repo_root=workdir,
        branch=branch,
        head_sha=head_sha,
        is_git=True,
        git_dir=git_dir,
    )


def get_commit_diff(repo_root: Path, base_sha: str, target_sha: str = "HEAD") -> GitDiff | None:
    """Compute file-level delta between `base_sha` and `target_sha` using libgit2."""
    repo = open_repository(repo_root)
    if repo is None or repo.head_is_unborn or base_sha in ("UNBORN", "NO_GIT", ""):
        return None

    try:
        base_obj = repo.revparse_single(base_sha)
        target_obj = repo.revparse_single(target_sha)
        base_commit = base_obj.peel(pygit2.Commit)
        target_commit = target_obj.peel(pygit2.Commit)
    except (KeyError, ValueError, pygit2.GitError):
        return None

    diff = repo.diff(base_commit.tree, target_commit.tree)
    diff.find_similar()

    result = GitDiff()
    for delta in diff.deltas:
        status = delta.status
        old_path = delta.old_file.path
        new_path = delta.new_file.path

        if status == pygit2.GIT_DELTA_ADDED:
            result.added.add(new_path)
        elif status == pygit2.GIT_DELTA_DELETED:
            result.deleted.add(old_path)
        elif status == pygit2.GIT_DELTA_MODIFIED:
            result.modified.add(new_path)
        elif status == pygit2.GIT_DELTA_RENAMED:
            if old_path:
                result.deleted.add(old_path)
            if new_path:
                result.added.add(new_path)
        elif status == pygit2.GIT_DELTA_COPIED and new_path:
            result.added.add(new_path)
    return result


def get_working_dirty_paths(repo_root: Path) -> tuple[set[str], set[str]]:
    """Return `(changed_or_untracked, deleted)` paths in the working tree."""
    repo = open_repository(repo_root)
    if repo is None:
        return (set(), set())

    changed: set[str] = set()
    deleted: set[str] = set()
    for path, flags in repo.status().items():
        if flags & (pygit2.GIT_STATUS_WT_DELETED | pygit2.GIT_STATUS_INDEX_DELETED):
            deleted.add(path)
        elif flags & (
            pygit2.GIT_STATUS_WT_MODIFIED
            | pygit2.GIT_STATUS_WT_NEW
            | pygit2.GIT_STATUS_WT_RENAMED
            | pygit2.GIT_STATUS_INDEX_MODIFIED
            | pygit2.GIT_STATUS_INDEX_NEW
            | pygit2.GIT_STATUS_INDEX_RENAMED
        ):
            changed.add(path)
    return (changed, deleted)
