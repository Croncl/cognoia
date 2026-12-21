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
from typing import Any

from cognoia.agents.setup import setup_agent

# `init` and `index` never install packages: vector search needs one of these extras installed.
EMBED_INSTALL_HINT = (
    'uv tool install --force "cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia" '
    "(ONNX int8 on CPU, ~0.65 GB; or [vec]: torch, uses the GPU, ~6.5 GB)"
)

# Marker file that tells us an agent was configured by `cognoia setup <agent>`.
AGENT_MARKERS = {
    "claudecode": ".claude/skills/cognoia/SKILL.md",
    "codex": ".agents/skills/cognoia/SKILL.md",
    "cursor": ".cursor/rules/cognoia.mdc",
    "gemini": ".gemini/skills/cognoia/SKILL.md",
    # Codex writes the same skill path; only Antigravity writes this file.
    "antigravity": ".agents/mcp_config.json",
    "qwen": ".qwen/skills/cognoia/SKILL.md",
    "roo": ".roo/rules/cognoia.md",
    "cline": ".clinerules/cognoia.md",
    "continue": ".continue/rules/cognoia.md",
}
# Files written with this machine's absolute path: they must not be committed.
LOCAL_AGENT_FILES = {
    "claudecode": (".mcp.json", ".claude/settings.json"),
    "codex": (".codex/config.toml",),
    "cursor": (".cursor/mcp.json",),
    "gemini": (".gemini/settings.json",),
    "antigravity": (".agents/mcp_config.json",),
    "qwen": (".qwen/settings.json",),
    "roo": (".roo/mcp.json",),
    "continue": (".continue/mcpServers/cognoia.yaml",),
}


@dataclass
class Step:
    done: bool
    text: str


def configured_agents(root: Path) -> list[str]:
    """Agents already set up in this project: those whose marker file (AGENT_MARKERS) exists."""
    return [agent for agent, marker in AGENT_MARKERS.items() if (root / marker).exists()]


def configure_agents(
    root: Path, wanted: str | None, also: list[str] | tuple[str, ...] = ()
) -> tuple[list[str], list[str]]:
    """Set up `wanted` (if any) and the `also` agents (the user config's `setup_agents`, ADR-087)
    that are missing, and refresh every agent already configured.

    Returns (newly configured, refreshed). Re-running setup is safe: it only replaces
    Cognoia's own entries and keeps the user's hooks and MCP servers. Unknown names are skipped.
    """
    from cognoia.agents.setup import SUPPORTED_AGENTS

    existing = configured_agents(root)
    asked = [a for a in dict.fromkeys([*([wanted] if wanted else []), *also]) if a in SUPPORTED_AGENTS]
    new = [a for a in asked if a not in existing]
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


PT_HINT = ("ar", "er", "ir", "cao", "coes", "dade", "mento", "agem")


def upgrade_reasons(nodes: int, profile: dict[str, int]) -> list[str]:
    """Why vector search would pay off here (empty list: light mode is enough)."""
    reasons = []
    if nodes >= 500:
        reasons.append(f"{nodes} symbols: text search starts to miss")
    if profile.get("docs", 0) + profile.get("notebook_cells", 0) >= 50:
        reasons.append("much documentation/notebooks: questions match by meaning, not exact words")
    if profile.get("pt_names", 0) >= 0.2 * max(1, profile.get("names", 0)):
        reasons.append("Portuguese names: semantic search bridges Portuguese and English")
    return reasons


def project_profile(db: Any, branch: str) -> dict[str, int]:
    """Content profile of `branch` feeding `upgrade_reasons`: docs = doc_section nodes,
    notebook_cells = notebook_cell nodes, names = function/method/class symbols,
    pt_names = of those, ones ending in Portuguese-typical suffixes (PT_HINT)."""
    rows = db.struct_conn.execute(
        "SELECT kind, name FROM code_nodes WHERE branch = ?", (branch,)
    ).fetchall()
    names = [r[1] for r in rows if r[0] in ("function", "method", "class")]
    pt = sum(1 for n in names if any(part.endswith(PT_HINT) for part in n.lower().split("_") if len(part) > 3))
    return {
        "docs": sum(1 for r in rows if r[0] == "doc_section"),
        "notebook_cells": sum(1 for r in rows if r[0] == "notebook_cell"),
        "names": len(names),
        "pt_names": pt,
    }


def checklist(
    root: Path,
    *,
    agents: list[str],
    git_hooks: bool | None,
    vec_enabled: bool,
    nodes: int,
    unverified: int,
    profile: dict[str, int] | None = None,
    vec_backend: str | None = None,
    git_hooks_problem: str | None = None,
) -> list[Step]:
    """Status lines printed by `init`; `vec_backend` is `resolve_backend(cfg)` (None: none installed).

    `git_hooks_problem` is set when the hooks were written but Git will not run them (ADR-083).
    """
    steps: list[Step] = [Step(True, f"Index ready: {nodes} symbols.")]
    if agents:
        steps.append(Step(True, f"Agent setup up to date: {', '.join(agents)} (skill, MCP server, hooks)."))
    else:
        steps.append(Step(False, "No agent configured. Run: cognoia setup claudecode"))
    if "claudecode" in agents and (root / ".claude" / "commands" / "cg.md").exists():
        steps.append(
            Step(True, "Command /cg ready: '/cg <question>' makes Claude answer through the graph.")
        )
    if git_hooks:
        steps.append(Step(True, "Git hooks installed: the index updates by itself after commits and checkouts."))
    elif git_hooks is False:
        steps.append(Step(False, "Git hooks not installed. Optional: cognoia hooks git install"))
    if git_hooks_problem:
        steps.append(Step(False, f"Git hooks installed but not executable. {git_hooks_problem}"))

    leaking = committable_local_files(root, agents)
    if leaking:
        steps.append(
            Step(False, f"Add to .gitignore (they hold this machine's paths): {', '.join(leaking)}")
        )
    if "claudecode" in agents:
        # The VS Code/VSCodium extension loads project MCP servers without a stored approval;
        # the terminal CLI may ask once. Either way, only a new session picks up changes.
        steps.append(
            Step(
                False,
                "Open a NEW Claude Code session in this folder (in VS Code/VSCodium: close and reopen, "
                "or Developer: Reload Window) and check with /mcp that 'cognoia' is connected"
                + ("." if mcp_approved(root) else "; if it asks to approve 'cognoia', accept."),
            )
        )
    if unverified:
        steps.append(
            Step(False, f"{unverified} memories are unverified and hidden from agents. Review: cognoia memory review")
        )
    if vec_enabled and vec_backend is None:
        # standard mode alone installs nothing: without a backend the search is silently text-only
        steps.append(
            Step(
                False,
                "Semantic search is on in the config, but no embedding backend is installed, so "
                f"search is text-only (FTS5). Install one: {EMBED_INSTALL_HINT}; then run: cognoia index",
            )
        )
    elif vec_enabled:
        steps.append(Step(True, f"Semantic search on: BGE-M3 through {vec_backend}."))
    if not vec_enabled:
        minutes = max(1, round(nodes * 1.5 / 60))
        how = (
            f"cognoia init --mode standard (first indexing ~{minutes} min on CPU; "
            "downloads the model if not cached yet)"
        )
        if vec_backend is None:
            how = f"{EMBED_INSTALL_HINT}, then {how}"
        reasons = upgrade_reasons(nodes, profile or {})
        if reasons:
            steps.append(Step(False, f"Recommended: semantic search ({'; '.join(reasons)}). Run: {how}"))
        else:
            steps.append(Step(True, f"Light mode (text search) fits this project. Optional: {how}"))
    return steps


LOCAL_AGENT_FILES_COMMENT = "# Cognoia: agent configs with this machine's paths (keep out of Git)"


def ignore_local_agent_files(root: Path, agents: list[str]) -> list[str]:
    """Add the agents' machine-path files (LOCAL_AGENT_FILES) to .gitignore; returns the lines added.

    `cognoia init` calls it, so an agent set up through `setup_agents` in another project never
    leaves its absolute paths for Git to pick up (ADR-087).
    """
    wanted = [p for a in agents for p in LOCAL_AGENT_FILES.get(a, ())]
    gitignore = root / ".gitignore"
    content = gitignore.read_text(encoding="utf-8", errors="ignore") if gitignore.exists() else ""
    present = {ln.strip() for ln in content.splitlines()}
    missing = [p for p in dict.fromkeys(wanted) if p not in present]
    if not missing:
        return []
    block = ([] if LOCAL_AGENT_FILES_COMMENT in present else [LOCAL_AGENT_FILES_COMMENT]) + missing
    prefix = "" if not content or content.endswith("\n") else "\n"
    gitignore.write_text(content + prefix + "\n".join(block) + "\n", encoding="utf-8")
    return missing


def remove_local_agent_ignores(root: Path) -> bool:
    """Undo `ignore_local_agent_files` for `cognoia uninstall`: drop only the block under our
    comment, so lines the user wrote (even the same paths elsewhere) stay."""
    gitignore = root / ".gitignore"
    if not gitignore.is_file():
        return False
    ours = {p for paths in LOCAL_AGENT_FILES.values() for p in paths}
    lines = gitignore.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    in_block = False
    for ln in lines:
        if ln.strip() == LOCAL_AGENT_FILES_COMMENT:
            in_block = True
            continue
        if in_block and ln.strip() in ours:
            continue
        in_block = False
        out.append(ln)
    if out == lines:
        return False
    text = "\n".join(out).rstrip("\n")
    gitignore.write_text(text + "\n" if text else "", encoding="utf-8")
    return True
