"""Git hooks go where Git runs them (`core.hooksPath`) and say so when Git would skip them (ADR-083)."""

from __future__ import annotations

import os
from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia.agents.onboarding import checklist
from cognoia.cli import app
from cognoia.git_bridge.hooks import (
    HOOK_NAMES,
    NOEXEC_HINT,
    install_git_hooks,
    not_executable,
    uninstall_git_hooks,
)

runner = CliRunner()


def _make_repo(root: Path) -> pygit2.Repository:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])
    return repo


def test_hooks_go_to_git_dir_by_default(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    installed = install_git_hooks(tmp_path)
    assert installed == [tmp_path / ".git" / "hooks" / name for name in HOOK_NAMES]
    assert not_executable(installed) == []


def test_absolute_hooks_path_with_tilde_is_honoured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "proj")
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    repo.config["core.hooksPath"] = "~/hooks/proj"
    installed = install_git_hooks(tmp_path / "proj")
    assert {p.parent for p in installed} == {home / "hooks" / "proj"}
    assert not (tmp_path / "proj" / ".git" / "hooks" / "post-commit").exists()
    # uninstall finds them in the same place
    assert len(uninstall_git_hooks(tmp_path / "proj")) == len(HOOK_NAMES)
    assert not (home / "hooks" / "proj" / "post-commit").exists()


def test_relative_hooks_path_is_taken_from_the_working_tree(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    repo.config["core.hooksPath"] = ".githooks"
    installed = install_git_hooks(tmp_path)
    assert {p.parent for p in installed} == {tmp_path / ".githooks"}


def test_not_executable_flags_files_without_the_execute_bit(tmp_path: Path) -> None:
    plain = tmp_path / "post-commit"
    plain.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    plain.chmod(0o644)
    assert not_executable([plain]) == [plain]


def test_hooks_install_fails_loudly_when_git_would_skip_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # exFAT and similar mounts accept chmod but keep no execute bit: simulate that.
    _make_repo(tmp_path)
    monkeypatch.setattr("cognoia.cli.project.not_executable", lambda paths: list(paths))
    res = runner.invoke(app, ["hooks", "git", "install", "--path", str(tmp_path)])
    assert res.exit_code == 1
    assert "not executable" in res.output and "core.hooksPath" in res.output


def test_hooks_install_reports_where_they_went(tmp_path: Path) -> None:
    _make_repo(tmp_path)
    res = runner.invoke(app, ["hooks", "git", "install", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert "Installed 3 git hooks" in res.output
    assert os.access(tmp_path / ".git" / "hooks" / "post-merge", os.X_OK)


def test_checklist_reports_hooks_git_will_skip(tmp_path: Path) -> None:
    steps = checklist(
        tmp_path, agents=[], git_hooks=None, vec_enabled=False, nodes=1, unverified=0, git_hooks_problem=NOEXEC_HINT
    )
    texts = [s.text for s in steps if not s.done]
    assert any(t.startswith("Git hooks installed but not executable.") for t in texts)
    assert not any("index updates by itself" in s.text for s in steps)


def test_doctor_check_reports_each_hook_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cognoia.git_bridge.hooks import git_hooks_status
    from cognoia.health import _git_hooks_check

    assert _git_hooks_check(tmp_path / "nowhere")["detail"] == "not a Git repository"
    repo = _make_repo(tmp_path / "proj")
    proj = tmp_path / "proj"
    assert _git_hooks_check(proj)["status"] == "ok"  # not installed is fine: hooks are optional

    install_git_hooks(proj)
    assert _git_hooks_check(proj)["detail"].startswith("3 hooks active")

    (proj / ".git" / "hooks" / "post-merge").unlink()
    check = _git_hooks_check(proj)
    assert check["status"] == "warn" and "post-merge" in check["detail"]

    # hooksPath moved away: the old blocks in .git/hooks are never run by Git
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo.config["core.hooksPath"] = "~/hooks"
    check = _git_hooks_check(proj)
    assert check["status"] == "warn" and "ignored" in check["detail"]
    st = git_hooks_status(proj)
    assert st is not None and len(st["ignored"]) == 2 and st["installed"] == []

    uninstall_git_hooks(proj)  # works on the hooksPath folder, which is empty
    del repo.config["core.hooksPath"]
    uninstall_git_hooks(proj)
    repo.config["core.hooksPath"] = "~/hooks"
    install_git_hooks(proj)
    assert _git_hooks_check(proj)["status"] == "ok"
    monkeypatch.setattr("cognoia.git_bridge.hooks.not_executable", lambda paths: list(paths))
    check = _git_hooks_check(proj)
    assert check["status"] == "warn" and "not executable" in check["detail"]
