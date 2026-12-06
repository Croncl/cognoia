"""Configure SynGraph Skill, MCP server, and hooks for supported coding agents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SUPPORTED_AGENTS = ("claudecode", "codex", "cursor", "gemini", "antigravity")

_SKILL_FALLBACK = """---
name: syngraph
description: Use SynGraph structural code graph and versioned episodic memory before exploring files.
---

1. Before Glob/Grep/Read: call `query_brain` or `inspect_context`.
2. Read only the `start_line`/`end_line` slice returned by the graph.
3. Load `memory_ops(action="history")` only on demand.
4. Save knowledge with `remember` using the Memory Protocol: what / why / where / learned, plus a `topic_key` (`area/subject`; ask `memory_ops(action="suggest_topic")` when unsure).
5. Resolve overlaps with `memory_ops(action="compare")` then `action="judge"`; resolve `stale` alerts with `action="confirm"`.
6. Before finishing long work, call `session_summary(goal, discoveries, completed, next_steps, files)`.
7. Call `graph_overview(mode="diagnostics")` for cycles/coupling and `mode="health"` when SynGraph itself looks wrong.
"""

_AGENTS_MD_BLOCK = """
<!-- SYNGRAPH START -->
## SynGraph Navigation & Memory Protocol

- Before exploring with `Glob`/`Grep`/`Read`, call `query_brain` or `inspect_context` via the `syngraph` MCP server.
- Read only the `start_line`–`end_line` ranges returned by SynGraph.
- Save non-obvious fixes and rules with `remember` using the Memory Protocol (`what`, `why`, `where`, `learned`) and a stable `topic_key`; anchor them to the modified symbols.
- Resolve overlapping memories with `memory_ops(action="compare")` / `action="judge"`; confirm `stale` or `needs_review` memories with `memory_ops(action="confirm")`.
- Before ending a long session, call `session_summary` so the next session can resume.
- When debugging dependency cycles or evaluating refactoring blast radius, call `graph_overview(mode="diagnostics")` (or `syngraph doctor --json`).
<!-- SYNGRAPH END -->
"""


def _read_skill_text() -> str:
    repo_skill = Path(__file__).resolve().parents[3] / "skill" / "SKILL.md"
    if repo_skill.is_file():
        return repo_skill.read_text(encoding="utf-8")
    return _SKILL_FALLBACK


def _merge_json_file(path: Path, updater: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    updater(data)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _upsert_agents_md(path: Path) -> Path:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if "<!-- SYNGRAPH START -->" in existing:
        return path
    sep = "" if not existing or existing.endswith("\n") else "\n"
    path.write_text(existing + sep + _AGENTS_MD_BLOCK.lstrip("\n"), encoding="utf-8")
    return path


def setup_agent(repo_root: Path, agent: str) -> list[Path]:
    """Generate Skill, MCP config, and hooks/rules for `agent` inside `repo_root`."""
    norm = agent.lower().strip()
    if norm not in SUPPORTED_AGENTS:
        raise ValueError(
            f"Unsupported agent '{agent}'. Choose from: {', '.join(SUPPORTED_AGENTS)}"
        )

    root = repo_root.resolve()
    skill_text = _read_skill_text()
    written: list[Path] = []
    mcp_entry = {
        "command": "syngraph",
        "args": ["mcp", "--path", str(root)],
    }

    if norm == "claudecode":
        skill_path = root / ".claude" / "skills" / "syngraph" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)

        written.append(
            _merge_json_file(
                root / ".mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("syngraph", mcp_entry),
            )
        )

        def _update_claude_hooks(data: dict[str, Any]) -> None:
            hooks = data.setdefault("hooks", {})
            hooks["SessionStart"] = [
                {"hooks": [{"type": "command", "command": f"syngraph hook session-start --path {root}"}]}
            ]
            hooks["UserPromptSubmit"] = [
                {"hooks": [{"type": "command", "command": f"syngraph hook prompt-submit --path {root}"}]}
            ]
            hooks["PreToolUse"] = [
                {
                    "matcher": "Bash|Grep|Glob|Read",
                    "hooks": [{"type": "command", "command": f"syngraph hook pre-tool-use --path {root}"}],
                }
            ]

        written.append(_merge_json_file(root / ".claude" / "settings.json", _update_claude_hooks))

    elif norm == "codex":
        skill_path = root / ".agents" / "skills" / "syngraph" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))

    elif norm == "cursor":
        rule_path = root / ".cursor" / "rules" / "syngraph.mdc"
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(
            "---\ndescription: SynGraph navigation and memory rules\nalwaysApply: true\n---\n\n"
            + skill_text,
            encoding="utf-8",
        )
        written.append(rule_path)
        written.append(
            _merge_json_file(
                root / ".cursor" / "mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("syngraph", mcp_entry),
            )
        )

    elif norm == "gemini":
        skill_path = root / ".gemini" / "skills" / "syngraph" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)

        def _update_gemini(data: dict[str, Any]) -> None:
            data.setdefault("mcpServers", {})["syngraph"] = mcp_entry
            hooks = data.setdefault("hooks", {})
            hooks["SessionStart"] = [
                {"hooks": [{"type": "command", "command": f"syngraph hook session-start --path {root}"}]}
            ]
            hooks["BeforeTool"] = [
                {
                    "matcher": "Bash|Grep|Glob|Read",
                    "hooks": [{"type": "command", "command": f"syngraph hook pre-tool-use --path {root}"}],
                }
            ]

        written.append(_merge_json_file(root / ".gemini" / "settings.json", _update_gemini))

    elif norm == "antigravity":
        skill_path = root / ".agent" / "skills" / "syngraph" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))

    return written
