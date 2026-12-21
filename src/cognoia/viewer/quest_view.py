"""Questboard tab of the viewer (ADR-077): quests by status and by area, who is doing what, history.

The area of a quest comes from its targets, with the same path rules the Arquitetura tab uses
(`path_role`), plus `docs` for documentation files and `integration` when the targets span
several areas. The agent program and model come from the runner's start note.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from cognoia.agents.onboarding import configured_agents
from cognoia.ast_engine.roles import ROLE_LABEL, ROLE_ORDER, path_role
from cognoia.config import CognoiaConfig, load_config, shared_data_dir
from cognoia.quests.board import QUESTS_FILE, STATUSES, Quest, QuestBoard, recipients
from cognoia.quests.runner import agent_of_note, model_of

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
# `cognoia setup <agent>` name -> (product, name it acts under on the board). Chat agents are
# named by the COGNOIA_AGENT their setup writes (codex, qwen, roo, cline, continue) or by their MCP
# client name (claude-code).
CHAT_AGENTS = {
    "claudecode": ("Claude Code", "claude-code"),
    "codex": ("Codex", "codex"),
    "qwen": ("Qwen Code", "qwen"),
    "roo": ("Roo Code", "roo"),
    "cline": ("Cline", "cline"),
    "continue": ("Continue", "continue"),
    "cursor": ("Cursor", "cursor"),
    "gemini": ("Gemini CLI", "gemini-cli"),
    "antigravity": ("Antigravity", "antigravity"),
}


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


def available_agents(repo_root: Path, cfg: CognoiaConfig) -> dict[str, dict[str, Any]]:
    """Agents that can take quests here, before any quest is run: the headless runners of the
    config (`local` and `[quest_agents.*]`) and the chat agents set up with `cognoia setup`."""
    roster: dict[str, dict[str, Any]] = {}

    def entry(name: str) -> dict[str, Any]:
        return roster.setdefault(name, {"name": name, "kinds": [], "product": "", "cmd": "", "program": "",
                                        "model": "", "context_tokens": 0, "setup": "", "exclusive": ""})

    runners = ({"local": (cfg.quest_agent_cmd, cfg.quest_context_tokens, "", cfg.quest_exclusive)}
               if cfg.quest_agent_cmd else {})
    runners |= {n: (a.cmd, a.context_tokens, a.model, a.exclusive) for n, a in cfg.quest_agents.items() if a.cmd}
    for name, (cmd, window, model, exclusive) in runners.items():
        e = entry(name)
        e["kinds"].append("runner")
        e["exclusive"] = exclusive  # machine-wide slot shared with other runners (ADR-084)
        e["cmd"], e["context_tokens"] = cmd, window
        e["program"] = PurePosixPath(cmd.split()[0]).name if cmd.split() else ""
        e["model"] = model or model_of(cmd)
    for agent in configured_agents(repo_root):
        product, name = CHAT_AGENTS.get(agent, (agent, agent))
        e = entry(name)
        e["kinds"].append("chat")
        e["product"], e["setup"] = product, agent
    for name, role in cfg.quest_roles.items():
        if name in roster:
            roster[name]["role"] = role
    return roster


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
        cfg = load_config(repo_root)
        return {**head, "exists": False, "quests": [], "history": [], "agents": _agent_list(repo_root, cfg, [], [])}
    with QuestBoard(repo_root) as board:
        quests = board.list(statuses=None)
        # One read in insertion order: events in the same second keep the order they happened in.
        rows = board.conn.execute("SELECT seq, at, actor, event, note FROM quest_events ORDER BY rowid").fetchall()
    events: dict[int, list[dict[str, str]]] = {}
    for r in rows:
        events.setdefault(r["seq"], []).append({k: r[k] for k in ("at", "actor", "event", "note")})
    cards = [_card(q, events.get(q.seq, [])) for q in quests]
    cfg = load_config(repo_root)
    guesses = configured_models(cfg)
    for c in cards:
        if not c["model"] and c.get("holder") in guesses:
            c["model"], c["model_guess"] = guesses[c["holder"]], True
    title = {q.seq: (q.id, q.title) for q in quests}
    history = [
        {k: r[k] for k in ("at", "actor", "event", "note")} | {"quest": title[r["seq"]][0], "title": title[r["seq"]][1]}
        for r in reversed(rows[-HISTORY_LIMIT:])
        if r["seq"] in title
    ]
    agent_list = _agent_list(repo_root, cfg, cards, rows)
    return {**head, "exists": True, "quests": cards, "history": history, "agents": agent_list}


def _agent_list(
    repo_root: Path, cfg: CognoiaConfig, cards: list[dict[str, Any]], rows: list[Any]
) -> list[dict[str, Any]]:
    """Available agents (config and setup) plus anyone who has held a quest, with what each one
    is doing, has done and has waiting for it; the tab shows the details on hover."""
    agents = available_agents(repo_root, cfg)
    for name in {c["holder"] for c in cards if c.get("holder")}:
        agents.setdefault(name, {"name": name, "kinds": [], "product": "", "cmd": "", "program": "",
                                 "model": "", "context_tokens": 0, "setup": ""})
    for a in agents.values():
        a.update(working=[], review=0, done=0, queue=0, models=set(), last_at="")
        if a["model"]:
            a["models"].add(a["model"])
    for c in cards:
        holder = agents.get(c.get("holder") or "")
        if holder is not None:
            if c["model"]:
                holder["models"].add(c["model"])
            if c["status"] == "claimed":
                holder["working"].append(c["id"])
            elif c["status"] in ("review", "done"):
                holder[c["status"]] += 1
        if c["status"] == "open":
            for a in agents.values():
                if {a["name"], a.get("role")} & set(recipients(c.get("to"))):
                    a["queue"] += 1
    for r in rows:
        if r["actor"] in agents:
            agents[r["actor"]]["last_at"] = max(agents[r["actor"]]["last_at"], r["at"])
    out = [{**a, "models": sorted(a["models"])} for a in agents.values()]
    out.sort(key=lambda a: (-len(a["working"]), not a["kinds"], -a["done"], a["name"]))
    return out
