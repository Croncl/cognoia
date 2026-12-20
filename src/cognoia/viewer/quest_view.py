"""Questboard tab of the viewer (ADR-077): quests by status and by area, who is doing what, history.

The area of a quest comes from its targets, with the same path rules the Arquitetura tab uses
(`path_role`), plus `docs` for documentation files and `integration` when the targets span
several areas. The agent program and model come from the runner's start note.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from cognoia.ast_engine.roles import ROLE_LABEL, ROLE_ORDER, path_role
from cognoia.config import CognoiaConfig, load_config, shared_data_dir
from cognoia.quest_runner import agent_of_note, model_of
from cognoia.quests import QUESTS_FILE, STATUSES, Quest, QuestBoard

AREA_ORDER = (*ROLE_ORDER[:-1], "docs", "integration", "test", "general")
AREA_LABEL = {**ROLE_LABEL, "docs": "documentação", "integration": "integração", "general": "geral"}
STATUS_LABEL = {
    "open": "aberta",
    "claimed": "em execução",
    "review": "em revisão",
    "blocked": "bloqueada",
    "done": "concluída",
    "cancelled": "cancelada",
}
DOC_SUFFIXES = frozenset({".md", ".rst", ".txt", ".adoc"})
HISTORY_LIMIT = 60


def target_path(target: str) -> str:
    """A target is a file or a graph node id (`path::Symbol`)."""
    return target.split("::", 1)[0]


def quest_area(targets: list[str]) -> str:
    areas = set()
    for t in targets:
        path = target_path(t)
        areas.add("docs" if PurePosixPath(path).suffix.lower() in DOC_SUFFIXES else path_role(path))
    if not areas:
        return "general"
    if len(areas) == 1:
        return areas.pop()
    return "integration"


def configured_models(cfg: CognoiaConfig) -> dict[str, str]:
    """Model each runner name uses now, for quests run before the start note named it."""
    models = {"local": model_of(cfg.quest_agent_cmd)}
    for name, agent in cfg.quest_agents.items():
        models[name] = agent.model or model_of(agent.cmd)
    return {name: model for name, model in models.items() if model}


def _card(q: Quest, events: list[dict[str, str]]) -> dict[str, Any]:
    agent = model = started = ""
    for e in events:
        found = agent_of_note(e["note"])
        if found:
            (agent, model), started = found, e["at"]
    card: dict[str, Any] = {
        **q.full(),
        "area": quest_area(q.targets),
        "created_at": q.created_at,
        "updated_at": q.updated_at,
        "agent": agent,
        "model": model,
        "started_at": started,
        "events": events,
    }
    if q.status == "claimed" and not started:
        card["started_at"] = next((e["at"] for e in reversed(events) if e["event"] == "claim"), "")
    return card


def build_questboard_view(repo_root: Path) -> dict[str, Any]:
    """Everything the tab shows; `exists` is False when nobody has posted a quest yet."""
    head = {
        "statuses": list(STATUSES),
        "status_labels": STATUS_LABEL,
        "area_labels": {a: AREA_LABEL[a] for a in AREA_ORDER},
        "now": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    if not (shared_data_dir(repo_root) / QUESTS_FILE).is_file():
        return {**head, "exists": False, "quests": [], "history": [], "agents": []}
    with QuestBoard(repo_root) as board:
        quests = board.list(statuses=None)
        # One read in insertion order: events in the same second keep the order they happened in.
        rows = board.conn.execute("SELECT seq, at, actor, event, note FROM quest_events ORDER BY rowid").fetchall()
    events: dict[int, list[dict[str, str]]] = {}
    for r in rows:
        events.setdefault(r["seq"], []).append({k: r[k] for k in ("at", "actor", "event", "note")})
    cards = [_card(q, events.get(q.seq, [])) for q in quests]
    guesses = configured_models(load_config(repo_root))
    for c in cards:
        if not c["model"] and c.get("holder") in guesses:
            c["model"], c["model_guess"] = guesses[c["holder"]], True
    title = {q.seq: (q.id, q.title) for q in quests}
    history = [
        {k: r[k] for k in ("at", "actor", "event", "note")} | {"quest": title[r["seq"]][0], "title": title[r["seq"]][1]}
        for r in reversed(rows[-HISTORY_LIMIT:])
        if r["seq"] in title
    ]
    agents: dict[str, dict[str, Any]] = {}
    for c in cards:
        if not c.get("holder"):
            continue
        a = agents.setdefault(c["holder"], {"name": c["holder"], "working": [], "review": 0, "done": 0, "models": set()})
        if c["model"]:
            a["models"].add(c["model"])
        if c["status"] == "claimed":
            a["working"].append(c["id"])
        elif c["status"] in ("review", "done"):
            a[c["status"]] += 1
    agent_list = [{**a, "models": sorted(a["models"])} for a in agents.values()]
    agent_list.sort(key=lambda a: (-len(a["working"]), -a["done"], a["name"]))
    return {**head, "exists": True, "quests": cards, "history": history, "agents": agent_list}
