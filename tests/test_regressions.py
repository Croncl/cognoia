"""`cognoia check`: only what a change made worse (ADR-092), and what impact cannot see (ADR-091)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cognoia.agents.claude_hooks import handle_prompt_submit, handle_session_start
from cognoia.ast_engine.impact import diff_impact
from cognoia.ast_engine.indexer import index_repository
from cognoia.ast_engine.regressions import compare
from cognoia.cli import app
from cognoia.config import CognoiaConfig, save_config
from cognoia.quests.board import QuestBoard
from cognoia.quests.checks import CHECK_TAG, checked_submit
from cognoia.storage.db import CognoiaDB

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _repo(root: Path, layers: list[list[str]] | None = None) -> Path:
    _git(root, "init", "-q", "-b", "main")
    _write(root, {
        ".gitignore": ".cognoia/\n",
        "db.py": "def load():\n    return 1\n",
        "service.py": "from db import load\n\n\ndef serve():\n    return load()\n",
        # a cycle the project already has
        "old_a.py": "import old_b\n\n\ndef a():\n    return old_b.b()\n",
        "old_b.py": "import old_a\n\n\ndef b():\n    return old_a.a()\n",
        "tests/test_service.py": "from service import serve\n\n\ndef test_serve():\n    assert serve()\n",
    })
    save_config(root, CognoiaConfig(mode="light", use_vec=False, layers=layers or []))
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    index_repository(root, full=True, enable_vec=False)
    return root


CYCLE = {"db.py": "from service import serve\n\n\ndef load():\n    return 1\n\n\ndef warm():\n    return serve()\n"}


def _check(root: Path, *args: str) -> dict:
    res = runner.invoke(app, ["check", "--json", "-p", str(root), *args])
    assert res.exit_code == 0, res.output
    return json.loads(res.output)


def test_only_the_cycle_the_change_closes_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    assert _check(root)["findings"] == []  # old_a <-> old_b was there before

    _write(root, CYCLE)
    (found,) = _check(root)["findings"]
    assert (found["kind"], found["src"], found["dst"]) == ("cycle", "db.py", "service.py")
    assert found["path"] == ["service.py", "db.py"]
    assert found["link"] == "warm -> serve"

    strict = runner.invoke(app, ["check", "--strict", "-p", str(root)])
    assert strict.exit_code == 1
    assert "no layers declared" in " ".join(strict.output.split())  # says what it did not check


def test_committed_changes_are_compared_with_an_older_base(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    _write(root, CYCLE)
    _git(root, "commit", "-qam", "cycle")
    assert _check(root)["findings"] == []
    assert len(_check(root, "--base", "HEAD~1")["findings"]) == 1
    assert runner.invoke(app, ["check", "--base", "nope", "-p", str(root)]).exit_code == 2


def test_new_layer_violation(tmp_path: Path) -> None:
    root = _repo(tmp_path, layers=[["service.py"], ["db.py", "util.py"]])
    _write(root, {"util.py": "from service import serve\n\n\ndef helper():\n    return serve()\n"})
    (found,) = _check(root)["findings"]
    assert (found["kind"], found["src"], found["dst"]) == ("layer", "util.py", "service.py")


def test_a_link_between_untouched_files_is_not_blamed_on_the_change() -> None:
    base = {("a.py", "b.py"): "x"}
    now = {**base, ("b.py", "a.py"): "y"}
    assert compare(base, now, [], changed={"c.py"}) == []
    assert len(compare(base, now, [], changed={"b.py"})) == 1


def test_quest_hand_in_warns_about_a_cycle_of_its_branch(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    with QuestBoard(root) as b:
        q = b.post("Warm the cache", actor="claude-code", to="codex", targets=["db.py"])
        b.claim(q.id, actor="codex")
        wt = root / ".cognoia" / "worktrees" / q.id
        _git(root, "worktree", "add", "-q", str(wt), "-b", f"quest/{q.id}")
        _write(wt, CYCLE)
        _git(wt, "commit", "-qam", "warm")
        done, warnings = checked_submit(b, q.id, actor="codex", result="done", branch=f"quest/{q.id}")
    assert len(warnings) == 1 and "new cycle: db.py -> service.py -> db.py" in warnings[0]
    assert f"{CHECK_TAG} new cycle" in done.result
    assert done.status == "review"  # a warning for the reviewer, not a refusal


def test_the_agent_is_told_once_at_its_next_message(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    handle_session_start(root, session_id="s1")
    prompt = "agora ajuste o carregamento"
    assert "new cycle" not in handle_prompt_submit(root, prompt, session_id="s1")["text"]
    _write(root, CYCLE)
    assert "new cycle: db.py -> service.py -> db.py" in handle_prompt_submit(root, prompt, session_id="s1")["text"]
    _write(root, {"db.py": CYCLE["db.py"] + "\n\ndef more():\n    return 2\n"})
    assert "new cycle" not in handle_prompt_submit(root, prompt, session_id="s1")["text"]


@pytest.mark.parametrize("registered", [False, True])
def test_impact_names_changed_code_that_no_test_reaches(tmp_path: Path, registered: bool) -> None:
    root = _repo(tmp_path)
    deco = "@app.command()\n" if registered else ""
    _write(root, {
        "db.py": "def load():\n    return 2\n",
        "extra.py": f"{deco}def lonely():\n    return helper()\n\n\ndef helper():\n    return 1\n",
        "guess.py": "def call(x):\n    x.lonely()\n",
    })
    branch = index_repository(root, enable_vec=False).branch
    with CognoiaDB(root, enable_vec=False) as db:
        res = diff_impact(db, branch, root)
    load = next(r for r in res["changed"] if r["name"] == "load")
    assert load["nearest_test"] == {"name": "test_serve", "file_path": "tests/test_service.py", "steps": 2}
    # a command run by its framework is neither tested nor untested as far as the graph can tell
    assert {r["name"] for r in res["no_test"]} == ({"call"} if registered else {"call", "lonely", "helper"})
    assert res["unlinked_calls"] == [{"name": "lonely", "calls": 1, "files": ["guess.py"]}]
