"""`cognoia upgrade`: update the command as it was installed, then refresh every project (ADR-085)."""

from __future__ import annotations

from pathlib import Path

import pygit2
import pytest
from typer.testing import CliRunner

from cognoia import upgrade as up
from cognoia.cli import app
from cognoia.git_bridge.hooks import install_git_hooks

runner = CliRunner()


def _receipt(tmp_path: Path, requirement: str) -> Path:
    path = tmp_path / "uv-receipt.toml"
    path.write_text(f"[tool]\nrequirements = [{requirement}]\n", encoding="utf-8")
    return path


def _project(root: Path, *, git: bool = True) -> Path:
    if git:
        pygit2.init_repository(str(root), initial_head="main")
    (root / ".cognoia").mkdir(parents=True, exist_ok=True)
    (root / ".cognoia" / "config.toml").write_text("mode = 'light'\n", encoding="utf-8")
    return root


def test_reads_each_kind_of_uv_install(tmp_path: Path) -> None:
    editable = up.installed_tool(_receipt(tmp_path, '{ name = "cognoia", extras = ["mcp", "onnx"], editable = "/src/cognoia" }'))
    assert (editable.kind, editable.location, editable.extras) == ("editable", "/src/cognoia", ["mcp", "onnx"])
    git = up.installed_tool(_receipt(tmp_path, '{ name = "cognoia", git = "https://github.com/x/cognoia?rev=main#abc" }'))
    assert (git.kind, git.location) == ("git", "https://github.com/x/cognoia")
    assert up.installed_tool(_receipt(tmp_path, '{ name = "cognoia" }')).kind == "package"
    assert up.installed_tool(tmp_path / "missing.toml").kind == "unknown"


def test_tool_steps_follow_the_install_and_keep_extras() -> None:
    editable = up.ToolInstall("editable", "/src/cognoia", ["mcp", "viewer"])
    assert up.tool_steps(editable) == [
        ["git", "-C", "/src/cognoia", "pull", "--ff-only"],
        ["uv", "tool", "install", "--force", "-e", "/src/cognoia[mcp,viewer]"],
    ]
    assert up.tool_steps(editable, source="github") == [
        ["uv", "tool", "install", "--force", f"cognoia[mcp,viewer] @ git+{up.REPO_URL}"]
    ]
    git = up.ToolInstall("git", "https://example.com/fork", [])
    assert up.tool_steps(git) == [["uv", "tool", "install", "--force", "cognoia @ git+https://example.com/fork"]]
    with pytest.raises(ValueError):
        up.tool_steps(git, source="local")


def test_registry_and_scan_find_projects(tmp_path: Path) -> None:
    a = _project(tmp_path / "work" / "a")
    b = _project(tmp_path / "work" / "deep" / "b")
    _project(tmp_path / "work" / "a" / ".cognoia" / "worktrees" / "Q-001", git=False)  # never a project
    up.register_project(a)
    up.register_project(a)
    assert up.known_projects() == [a.resolve()]
    assert set(up.scan_projects([tmp_path / "work"])) == {a.resolve(), b.resolve()}
    up.forget_project(a)
    assert up.known_projects() == []


def test_project_step_keeps_agents_and_the_hooks_choice(tmp_path: Path) -> None:
    with_hooks = _project(tmp_path / "with")
    install_git_hooks(with_hooks)
    without = _project(tmp_path / "without")
    assert up.project_step(with_hooks, "cognoia")[-3:] == ["--agent", "none", "--git-hooks"]
    assert up.project_step(without, "cognoia")[-1] == "--no-git-hooks"


def test_init_registers_the_project(tmp_path: Path) -> None:
    pygit2.init_repository(str(tmp_path), initial_head="main")
    (tmp_path / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    res = runner.invoke(app, ["init", "--path", str(tmp_path), "--no-vec", "--agent", "none", "--no-git-hooks"])
    assert res.exit_code == 0, res.output
    assert tmp_path.resolve() in up.known_projects()


def test_dry_run_lists_every_step_and_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _project(tmp_path / "p")
    up.register_project(proj)
    monkeypatch.setattr("cognoia.cli.upgrade.installed_tool", lambda: up.ToolInstall("editable", "/src/c", ["mcp"]))
    monkeypatch.setattr("cognoia.cli.upgrade.subprocess.run", lambda *a, **k: pytest.fail("ran a command"))
    res = runner.invoke(app, ["upgrade", "--dry-run"])
    assert res.exit_code == 0, res.output
    out = " ".join(res.output.split())  # Rich wraps long lines
    assert "extras [mcp]" in out  # brackets escaped, not eaten as markup
    assert "git -C /src/c pull --ff-only" in out
    assert f"init --path {proj.resolve()} --agent none --no-git-hooks" in out


def test_yes_runs_the_tool_then_each_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = _project(tmp_path / "p")
    up.register_project(proj)
    ran: list[list[str]] = []

    class Done:
        returncode = 0

    monkeypatch.setattr("cognoia.cli.upgrade.installed_tool", lambda: up.ToolInstall("git", "https://x/c", []))
    monkeypatch.setattr("cognoia.cli.upgrade.cognoia_command", lambda: "cognoia")
    monkeypatch.setattr("cognoia.cli.upgrade.subprocess.run", lambda argv, **k: ran.append(argv) or Done())
    res = runner.invoke(app, ["upgrade", "--yes"])
    assert res.exit_code == 0, res.output
    assert ran[0][:4] == ["uv", "tool", "install", "--force"]
    assert ran[1][:4] == ["cognoia", "init", "--path", str(proj.resolve())]


def test_a_failed_command_update_leaves_the_projects_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    up.register_project(_project(tmp_path / "p"))
    ran: list[list[str]] = []

    class Failed:
        returncode = 1

    monkeypatch.setattr("cognoia.cli.upgrade.installed_tool", lambda: up.ToolInstall("editable", "/src/c", []))
    monkeypatch.setattr("cognoia.cli.upgrade.subprocess.run", lambda argv, **k: ran.append(argv) or Failed())
    res = runner.invoke(app, ["upgrade", "--yes"])
    assert res.exit_code == 1
    assert len(ran) == 1 and ran[0][:2] == ["git", "-C"]  # stopped at git pull, no init
