"""What `cognoia init` sets up by itself, and what it can only tell the user to do.

`init` is the single entry point: on a new project it indexes and configures the agent and
Git hooks; on an existing one it refreshes everything (skills, agent hooks, Git hooks, index
format). Steps that need a person (approving the MCP server, opening a new agent session,
reviewing memories) are reported as a checklist with the exact command.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cognoia.agents.setup import SKILL_PATH, setup_agent

# Marker file that tells us an agent was configured by `cognoia setup <agent>`.
AGENT_MARKERS = {
    "claudecode": ".claude/skills/cognoia/SKILL.md",
    "codex": ".agents/skills/cognoia/SKILL.md",
    "cursor": ".cursor/rules/cognoia.mdc",
    "gemini": ".gemini/skills/cognoia/SKILL.md",
    "antigravity": ".agent/skills/cognoia/SKILL.md",
}
# Files written with this machine's absolute path: they must not be committed.
LOCAL_AGENT_FILES = {
    "claudecode": (".mcp.json", ".claude/settings.json"),
    "cursor": (".cursor/mcp.json",),
    "gemini": (".gemini/settings.json",),
}


@dataclass
class Step:
    done: bool
    text: str


def configured_agents(root: Path) -> list[str]:
    return [agent for agent, marker in AGENT_MARKERS.items() if (root / marker).exists()]


def skill_outdated(root: Path, agent: str) -> bool:
    marker = root / AGENT_MARKERS[agent]
    if not marker.exists():
        return False
    return SKILL_PATH.read_text(encoding="utf-8") not in marker.read_text(encoding="utf-8")


def configure_agents(root: Path, wanted: str | None) -> tuple[list[str], list[str]]:
    """Set up `wanted` (if any) and refresh every agent already configured.

    Returns (newly configured, refreshed). Re-running setup is safe: it only replaces
    Cognoia's own entries and keeps the user's hooks and MCP servers.
    """
    existing = configured_agents(root)
    new = [wanted] if wanted and wanted not in existing else []
    for agent in [*existing, *new]:
        setup_agent(root, agent)
    return new, existing


def mcp_approved(root: Path) -> bool:
    """Whether Claude Code has a stored approval for the project's `cognoia` MCP server."""
    candidates: list[dict] = []
    local = root / ".claude" / "settings.local.json"
    if local.is_file():
        try:
            candidates.append(json.loads(local.read_text(encoding="utf-8")))
        except ValueError:
            pass
    user_cfg = Path.home() / ".claude.json"
    if user_cfg.is_file():
        try:
            candidates.append(json.loads(user_cfg.read_text(encoding="utf-8")).get("projects", {}).get(str(root), {}))
        except (ValueError, AttributeError):
            pass
    return any(
        c.get("enableAllProjectMcpServers") or "cognoia" in (c.get("enabledMcpjsonServers") or [])
        for c in candidates
        if isinstance(c, dict)
    )


def committable_local_files(root: Path, agents: list[str]) -> list[str]:
    """Agent files holding absolute paths that Git would currently pick up."""
    paths = [p for a in agents for p in LOCAL_AGENT_FILES.get(a, ()) if (root / p).exists()]
    if not paths:
        return []
    try:
        res = subprocess.run(
            ["git", "check-ignore", "--no-index", *paths], cwd=root, capture_output=True, text=True, check=False
        )
    except OSError:
        return []
    if res.returncode not in (0, 1):  # not a git repo, or git missing
        return []
    ignored = set(res.stdout.split())
    return [p for p in paths if p not in ignored]


def checklist(
    root: Path,
    *,
    agents: list[str],
    git_hooks: bool | None,
    vec_enabled: bool,
    nodes: int,
    unverified: int,
) -> list[Step]:
    steps: list[Step] = [Step(True, f"Index ready: {nodes} symbols.")]
    if agents:
        steps.append(Step(True, f"Agent setup up to date: {', '.join(agents)} (skill, MCP server, hooks)."))
    else:
        steps.append(Step(False, "No agent configured. Run: cognoia setup claudecode"))
    if git_hooks:
        steps.append(Step(True, "Git hooks installed: the index updates by itself after commits and checkouts."))
    elif git_hooks is False:
        steps.append(Step(False, "Git hooks not installed. Optional: cognoia hooks git install"))

    leaking = committable_local_files(root, agents)
    if leaking:
        steps.append(
            Step(False, f"Add to .gitignore (they hold this machine's paths): {', '.join(leaking)}")
        )
    if "claudecode" in agents:
        if mcp_approved(root):
            steps.append(Step(True, "Claude Code MCP server 'cognoia' approved for this project."))
        else:
            steps.append(
                Step(
                    False,
                    "Approve the MCP server once: open a NEW Claude Code session in this folder and accept "
                    "'cognoia' (or run `claude` here). Check with /mcp.",
                )
            )
        steps.append(
            Step(False, "If a Claude Code session was already open here, start a new one so it loads this version.")
        )
    if unverified:
        steps.append(
            Step(False, f"{unverified} memories are unverified and hidden from agents. Review: cognoia memory review")
        )
    if not vec_enabled:
        minutes = max(1, round(nodes * 1.5 / 60))
        steps.append(
            Step(
                True,
                f"Light mode (text search). For semantic search: cognoia init --mode standard "
                f"(first indexing ~{minutes} min on CPU; downloads the ~2.3 GB model if not cached yet).",
            )
        )
    return steps
