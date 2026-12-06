"""Configure Cognoia Skill, MCP server, and hooks for supported coding agents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SUPPORTED_AGENTS = ("claudecode", "codex", "cursor", "gemini", "antigravity")
HOOK_COMMAND_PREFIX = "cognoia hook "
AGENTS_MD_START = "<!-- COGNOIA START -->"
AGENTS_MD_END = "<!-- COGNOIA END -->"

_SKILL_FALLBACK = """---
name: cognoia
description: Use Cognoia structural code graph and versioned episodic memory before exploring files.
---

1. Before Glob/Grep/Read: call `query_brain` or `inspect_context`.
2. Read only the `start_line`/`end_line` slice returned by the graph.
3. Load `memory_ops(action="history")` only on demand.
4. Save knowledge with `remember` using the Memory Protocol: what / why / where / learned, plus a `topic_key` (`area/subject`; ask `memory_ops(action="suggest_topic")` when unsure).
5. Resolve overlaps with `memory_ops(action="compare")` then `action="judge"`; resolve `stale` alerts with `action="confirm"`.
6. Before finishing long work, call `session_summary(goal, discoveries, completed, next_steps, files)`.
7. Call `graph_overview(mode="diagnostics")` for cycles/coupling and `mode="health"` when Cognoia itself looks wrong.
"""

_AGENTS_MD_BLOCK = """
<!-- COGNOIA START -->
## Cognoia Navigation & Memory Protocol

- Before exploring with `Glob`/`Grep`/`Read`, call `query_brain` or `inspect_context` via the `cognoia` MCP server.
- Read only the `start_line`–`end_line` ranges returned by Cognoia.
- Save non-obvious fixes and rules with `remember` using the Memory Protocol (`what`, `why`, `where`, `learned`) and a stable `topic_key`; anchor them to the modified symbols.
- Resolve overlapping memories with `memory_ops(action="compare")` / `action="judge"`; confirm `stale` or `needs_review` memories with `memory_ops(action="confirm")`.
- Before ending a long session, call `session_summary` so the next session can resume.
- When debugging dependency cycles or evaluating refactoring blast radius, call `graph_overview(mode="diagnostics")` (or `cognoia doctor --json`).
<!-- COGNOIA END -->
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


def _is_cognoia_hook(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    return any(
        isinstance(h, dict) and str(h.get("command", "")).startswith(HOOK_COMMAND_PREFIX)
        for h in entry.get("hooks", [])
    )


def _set_cognoia_hook(hooks: dict[str, Any], event: str, entry: dict[str, Any]) -> None:
    """Replace only Cognoia's own entry for `event`, keeping the user's other hooks."""
    current = hooks.get(event)
    kept = [e for e in current if not _is_cognoia_hook(e)] if isinstance(current, list) else []
    hooks[event] = [*kept, entry]


def _upsert_agents_md(path: Path) -> Path:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if AGENTS_MD_START in existing:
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
        "command": "cognoia",
        "args": ["mcp", "--path", str(root)],
    }

    if norm == "claudecode":
        skill_path = root / ".claude" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)

        written.append(
            _merge_json_file(
                root / ".mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("cognoia", mcp_entry),
            )
        )

        def _update_claude_hooks(data: dict[str, Any]) -> None:
            hooks = data.setdefault("hooks", {})
            _set_cognoia_hook(
                hooks,
                "SessionStart",
                {"hooks": [{"type": "command", "command": f"cognoia hook session-start --path {root}"}]},
            )
            _set_cognoia_hook(
                hooks,
                "UserPromptSubmit",
                {"hooks": [{"type": "command", "command": f"cognoia hook prompt-submit --path {root}"}]},
            )
            _set_cognoia_hook(
                hooks,
                "PreToolUse",
                {
                    "matcher": "Bash|Grep|Glob|Read",
                    "hooks": [{"type": "command", "command": f"cognoia hook pre-tool-use --path {root}"}],
                },
            )

        written.append(_merge_json_file(root / ".claude" / "settings.json", _update_claude_hooks))

    elif norm == "codex":
        skill_path = root / ".agents" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))

    elif norm == "cursor":
        rule_path = root / ".cursor" / "rules" / "cognoia.mdc"
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(
            "---\ndescription: Cognoia navigation and memory rules\nalwaysApply: true\n---\n\n"
            + skill_text,
            encoding="utf-8",
        )
        written.append(rule_path)
        written.append(
            _merge_json_file(
                root / ".cursor" / "mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("cognoia", mcp_entry),
            )
        )

    elif norm == "gemini":
        skill_path = root / ".gemini" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)

        def _update_gemini(data: dict[str, Any]) -> None:
            data.setdefault("mcpServers", {})["cognoia"] = mcp_entry
            hooks = data.setdefault("hooks", {})
            _set_cognoia_hook(
                hooks,
                "SessionStart",
                {"hooks": [{"type": "command", "command": f"cognoia hook session-start --path {root}"}]},
            )
            _set_cognoia_hook(
                hooks,
                "BeforeTool",
                {
                    "matcher": "Bash|Grep|Glob|Read",
                    "hooks": [{"type": "command", "command": f"cognoia hook pre-tool-use --path {root}"}],
                },
            )

        written.append(_merge_json_file(root / ".gemini" / "settings.json", _update_gemini))

    elif norm == "antigravity":
        skill_path = root / ".agent" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))

    return written


# ---------------------------------------------------------------------------
# Removal (`cognoia uninstall`)
# ---------------------------------------------------------------------------

_SKILL_PATHS = (
    (".claude", "skills", "cognoia"),
    (".agents", "skills", "cognoia"),
    (".gemini", "skills", "cognoia"),
    (".agent", "skills", "cognoia"),
    (".cursor", "rules", "cognoia.mdc"),
)
_MCP_FILES = (".mcp.json", ".cursor/mcp.json", ".gemini/settings.json")
_HOOK_FILES = (".claude/settings.json", ".gemini/settings.json")


def _prune_empty_dirs(path: Path, stop: Path) -> None:
    """Remove `path` and its parents while they are empty, never going above `stop`."""
    current = path
    while current != stop and current.is_dir() and not any(current.iterdir()):
        current.rmdir()
        current = current.parent


def _edit_json_file(path: Path, editor: Any) -> bool:
    """Apply `editor(data) -> changed`; delete the file if it ends up empty. Returns changed."""
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict) or not editor(data):
        return False
    if data:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        path.unlink()
    return True


def _drop_mcp_server(data: dict[str, Any]) -> bool:
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "cognoia" not in servers:
        return False
    del servers["cognoia"]
    if not servers:
        del data["mcpServers"]
    return True


def _drop_cognoia_hooks(data: dict[str, Any]) -> bool:
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept = [e for e in entries if not _is_cognoia_hook(e)]
        if len(kept) != len(entries):
            changed = True
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if changed and not hooks:
        del data["hooks"]
    return changed


def _strip_agents_md(path: Path) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    start = text.find(AGENTS_MD_START)
    end = text.find(AGENTS_MD_END)
    if start == -1 or end == -1:
        return False
    cleaned = (text[:start].rstrip("\n") + "\n" + text[end + len(AGENTS_MD_END) :].lstrip("\n")).strip("\n")
    if cleaned:
        path.write_text(cleaned + "\n", encoding="utf-8")
    else:
        path.unlink()
    return True


def remove_agent_config(repo_root: Path) -> list[str]:
    """Undo `setup_agent` for every supported agent, keeping anything that is not Cognoia's.

    Returns a human-readable list of what was removed or edited.
    """
    root = repo_root.resolve()
    done: list[str] = []

    for parts in _SKILL_PATHS:
        target = root.joinpath(*parts)
        if target.is_dir():
            for child in sorted(target.rglob("*"), reverse=True):
                child.unlink() if child.is_file() or child.is_symlink() else child.rmdir()
            target.rmdir()
        elif target.is_file():
            target.unlink()
        else:
            continue
        done.append(f"removed {target.relative_to(root)}")
        _prune_empty_dirs(target.parent, root)

    for rel in _MCP_FILES:
        if _edit_json_file(root / rel, _drop_mcp_server):
            done.append(f"removed MCP server from {rel}")
    for rel in _HOOK_FILES:
        if _edit_json_file(root / rel, _drop_cognoia_hooks):
            done.append(f"removed hooks from {rel}")
    for rel in _MCP_FILES + _HOOK_FILES:
        path = root / rel
        if not path.exists():
            _prune_empty_dirs(path.parent, root)

    if _strip_agents_md(root / "AGENTS.md"):
        done.append("removed Cognoia block from AGENTS.md")
    return done
