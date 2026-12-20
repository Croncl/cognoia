"""Questboard tab of the viewer (ADR-077): areas from targets, agent and model, history, route."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from cognoia.config import CognoiaConfig, save_config
from cognoia.quest_runner import started_label
from cognoia.quests import QuestBoard
from cognoia.viewer.quest_view import build_questboard_view, quest_area
from cognoia.viewer.server import make_viewer_handler


def test_area_comes_from_the_targets() -> None:
    assert quest_area(["src/app/cli.py"]) == "cli"
    assert quest_area(["src/app/cli.py::main"]) == "cli"  # graph node ids count by their file
    assert quest_area(["README.md", "docs/guide.rst"]) == "docs"
    assert quest_area(["src/app/cli.py", "README.md"]) == "integration"
    assert quest_area(["web/components/Button.tsx"]) == "ui"
    assert quest_area([]) == "general"


def test_view_shows_who_runs_what_with_which_model(tmp_path: Path) -> None:
    save_config(tmp_path, CognoiaConfig(mode="light", use_vec=False,
                                        quest_agent_cmd="qwen -m qwen3.5-4b {prompt}"))
    assert build_questboard_view(tmp_path)["exists"] is False  # no board created just by looking
    assert not (tmp_path / ".cognoia" / "quests.db").exists()

    with QuestBoard(tmp_path) as b:
        b.post("Docs", actor="claude-code", targets=["README.md"])
        b.post("Run it", actor="claude-code", to="codex", targets=["src/app/cli.py"])
        b.post("Old local quest", actor="claude-code", to="local", targets=["src/app/db.py"])
        b.claim("Q-002", actor="codex")
        b.note("Q-002", actor="codex", note=f"runner: agent started in quest/Q-002 ({started_label('/usr/bin/codex', 'gpt-x')})")
        b.claim("Q-003", actor="local")
        b.submit("Q-003", actor="local", result="done", branch="quest/Q-003")

    view = build_questboard_view(tmp_path)
    by_id = {q["id"]: q for q in view["quests"]}
    assert (by_id["Q-001"]["area"], by_id["Q-002"]["area"], by_id["Q-003"]["area"]) == ("docs", "cli", "data")
    running = by_id["Q-002"]
    assert (running["status"], running["holder"], running["agent"], running["model"]) == ("claimed", "codex", "codex", "gpt-x")
    assert running["started_at"]
    # Run before the start note named the model: the agent's model from config, flagged as a guess.
    assert (by_id["Q-003"]["model"], by_id["Q-003"].get("model_guess")) == ("qwen3.5-4b", True)
    assert "model_guess" not in running
    agents = {a["name"]: a for a in view["agents"]}
    assert agents["codex"]["working"] == ["Q-002"] and agents["codex"]["models"] == ["gpt-x"]
    assert agents["local"]["review"] == 1
    assert view["history"][0]["event"] == "submit" and view["history"][0]["quest"] == "Q-003"
    assert view["area_labels"]["integration"] == "integração"


def test_quests_route_and_tab(tmp_path: Path) -> None:
    save_config(tmp_path, CognoiaConfig(mode="light", use_vec=False))
    with QuestBoard(tmp_path) as b:
        b.post("Something", actor="human")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/quests") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
    assert data["exists"] and data["quests"][0]["title"] == "Something"
    assert 'data-tab="quests"' in page and "window.CognoiaQuests" in page
