"""User config: machine-wide runners and agents for every project, overridden per project (ADR-087)."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pygit2
from typer.testing import CliRunner

from cognoia.agents.onboarding import configured_agents
from cognoia.cli import app
from cognoia.config import config_path, load_config, save_config

runner = CliRunner()

USER = """
questboard = true
quest_exclusive = "gpu"
quest_agent_cmd = "qwen -m small {prompt}"
setup_agents = ["claudecode", "codex", "nope"]
mode = "light"   # not a machine setting: ignored here

[quest_roles]
roo = "local"

[quest_agents.codex]
cmd = "codex exec -"

[quest_agents.ms-qwen4]
cmd = "qwen -m remote {prompt}"
"""


def _user(tmp_path: Path, text: str = USER) -> None:
    path = Path(os.environ["COGNOIA_USER_CONFIG"])
    path.write_text(text, encoding="utf-8")


def _repo(root: Path) -> None:
    repo = pygit2.init_repository(str(root), initial_head="main")
    (root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    idx = repo.index
    idx.add_all()
    idx.write()
    sig = pygit2.Signature("T", "t@example.com")
    repo.create_commit("HEAD", sig, sig, "init", idx.write_tree(), [])


def test_user_settings_apply_and_the_project_wins(tmp_path: Path) -> None:
    _user(tmp_path)
    (tmp_path / ".cognoia").mkdir()
    config_path(tmp_path).write_text(
        'quest_exclusive = "cpu"\n\n[quest_agents.codex]\ncmd = "codex exec --project -"\n', encoding="utf-8"
    )
    cfg = load_config(tmp_path)
    assert cfg.questboard is True and cfg.quest_agent_cmd == "qwen -m small {prompt}"
    assert cfg.quest_exclusive == "cpu"  # a project value beats the user's
    assert cfg.quest_agents["codex"].cmd == "codex exec --project -"  # same name: project entry
    assert cfg.quest_agents["ms-qwen4"].cmd == "qwen -m remote {prompt}"  # other names merge in
    assert cfg.quest_roles == {"roo": "local"}
    assert cfg.mode == "standard"  # `mode` is per project: the user config cannot set it


def test_saving_never_copies_user_settings_into_the_project(tmp_path: Path) -> None:
    _user(tmp_path)
    cfg = load_config(tmp_path)
    cfg.quest_test_cmd = "pytest -q"
    save_config(tmp_path, cfg)
    saved = tomllib.loads(config_path(tmp_path).read_text(encoding="utf-8"))
    assert saved["quest_test_cmd"] == "pytest -q"
    for key in ("questboard", "quest_exclusive", "quest_agent_cmd", "setup_agents", "quest_roles"):
        assert key not in saved, key
    assert "ms-qwen4" not in saved.get("quest_agents", {})
    _user(tmp_path, 'quest_exclusive = "cpu"\n')  # a later change in the user config still applies
    assert load_config(tmp_path).quest_exclusive == "cpu"


def test_init_sets_up_the_user_agents_and_ignores_their_local_files(tmp_path: Path) -> None:
    _user(tmp_path)
    _repo(tmp_path)
    res = runner.invoke(app, ["init", "--no-vec", "--agent", "none", "--no-git-hooks", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert set(configured_agents(tmp_path)) == {"claudecode", "codex"}  # "nope" is skipped
    ignored = (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {".mcp.json", ".claude/settings.json", ".codex/config.toml"} <= set(ignored)
    assert "Add to .gitignore" not in " ".join(res.output.split())

    res = runner.invoke(app, ["uninstall", "--yes", "--path", str(tmp_path)])
    assert res.exit_code == 0, res.output
    gitignore = tmp_path / ".gitignore"  # created by Cognoia, so it goes once empty
    assert not gitignore.exists() or ".codex/config.toml" not in gitignore.read_text(encoding="utf-8")


def test_reinit_keeps_the_comments_of_an_unchanged_config(tmp_path: Path) -> None:
    _repo(tmp_path)
    args = ["init", "--no-vec", "--agent", "none", "--no-git-hooks", "--path", str(tmp_path)]
    assert runner.invoke(app, args).exit_code == 0
    path = config_path(tmp_path)
    path.write_text("# why the runner is set like this\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert runner.invoke(app, args).exit_code == 0
    assert path.read_text(encoding="utf-8").startswith("# why the runner is set like this")


def test_defaults_written_by_old_versions_do_not_hide_the_user_config(tmp_path: Path) -> None:
    _user(tmp_path)
    root = tmp_path / "old"
    (root / ".cognoia").mkdir(parents=True)
    config_path(root).write_text(
        'mode = "light"\nquestboard = false\nquest_agent_cmd = ""\nquest_exclusive = ""\n'
        'review_memories_from = []\n\n[quest_roles]\n\n[quest_agents]\n', encoding="utf-8")
    cfg = load_config(root)
    assert cfg.questboard and cfg.quest_exclusive == "gpu" and cfg.quest_agent_cmd == "qwen -m small {prompt}"
    assert set(cfg.quest_agents) == {"codex", "ms-qwen4"} and cfg.quest_roles == {"roo": "local"}

    save_config(root, cfg)
    saved = tomllib.loads(config_path(root).read_text(encoding="utf-8"))
    assert saved["mode"] == "light"
    assert not {"questboard", "quest_agent_cmd", "quest_exclusive", "quest_roles", "quest_agents"} & set(saved)
