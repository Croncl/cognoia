"""The sandbox mounts what the program needs to start, and nothing else of the home (ADR-100)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from cognoia.quests import sandbox

needs_bwrap = pytest.mark.skipif(
    not sandbox.available()
    or subprocess.run(["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True, check=False).returncode != 0,
    reason="needs a working bwrap",
)


def _script(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def _install(tools: Path) -> Path:
    """The layout of `npm -g` with Node unpacked in the home, which is what hid Cline."""
    _script(tools / "node-v1" / "bin" / "fakenode", '#!/bin/sh\nexec /bin/sh "$@"\n')
    (tools / "node").symlink_to("node-v1")
    (tools / "shims").mkdir()
    (tools / "shims" / "bin").mkdir()
    (tools / "shims" / "bin" / "fakenode").symlink_to(tools / "node" / "bin" / "fakenode")
    _script(tools / "npm" / "lib" / "node_modules" / "cline" / "bin" / "cline",
            "#!/usr/bin/env fakenode\necho started\n")
    (tools / "npm" / "bin").mkdir(parents=True)
    (tools / "npm" / "bin" / "cline").symlink_to("../lib/node_modules/cline/bin/cline")
    (tools / "npm" / "secret.txt").write_text("key")
    return tools


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tools = _install(tmp_path / "tools")
    monkeypatch.setenv("PATH", os.pathsep.join(
        [str(tools / "npm" / "bin"), str(tools / "shims" / "bin"), os.environ["PATH"]]))
    return tools


def test_program_dirs_follow_links_and_interpreter(tools: Path, tmp_path: Path) -> None:
    found = sandbox.program_dirs("cline", tmp_path / "main")

    assert set(found) == {
        tools / "npm" / "bin", tools / "npm" / "lib" / "node_modules",
        tools / "npm" / "lib" / "node_modules" / "cline" / "bin",
        tools / "shims" / "bin", tools / "node" / "bin",
    }


def test_program_dirs_never_open_the_main_checkout(tmp_path: Path) -> None:
    main = tmp_path / "main"
    _script(main / "bin" / "agent", "#!/bin/sh\n")

    assert sandbox.program_dirs(str(main / "bin" / "agent"), main) == []


@needs_bwrap
def test_a_program_installed_in_a_hidden_folder_starts(tools: Path, tmp_path: Path) -> None:
    main, worktree = tmp_path / "main", tmp_path / "worktree"
    main.mkdir()
    worktree.mkdir()
    argv = sandbox.wrap(["cline"], main=main, worktree=worktree, writable=True, network=True)

    run = subprocess.run(argv, capture_output=True, text=True, check=False)

    assert (run.returncode, run.stdout) == (0, "started\n"), run.stderr
    secret = sandbox.wrap(["cat", str(tools / "npm" / "secret.txt")], main=main, worktree=worktree,
                          writable=True, network=True)
    assert subprocess.run(secret, capture_output=True, check=False).returncode != 0
