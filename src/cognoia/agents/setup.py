"""Configure Cognoia Skill, MCP server, and hooks for supported coding agents."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

SUPPORTED_AGENTS = ("claudecode", "codex", "cursor", "gemini", "antigravity", "qwen", "roo", "cline", "continue")
# Claude Code names and the Gemini CLI / Qwen Code names of the same tools (see claude_hooks).
GUARD_MATCHER = "Bash|Grep|Glob|Read|run_shell_command|grep_search|search_file_content|glob|read_file"
HOOK_COMMAND_PREFIX = "cognoia hook "
AGENTS_MD_START = "<!-- COGNOIA START -->"
AGENTS_MD_END = "<!-- COGNOIA END -->"

# Canonical Memory Protocol skill, shipped inside the package so installs from
# PyPI/Git get the full text (not only editable installs).
SKILL_PATH = Path(__file__).with_name("SKILL.md")

_AGENTS_MD_BLOCK = """
<!-- COGNOIA START -->
## Cognoia Navigation & Memory Protocol

- Callers, a flow across functions, past decisions, or code you cannot name: call `inspect_context` or `query_brain` (`cognoia` MCP server) before `Glob`/`Grep`/`Read`.
- An exact value or string, a known file, a replace-all: `Grep`/`Read` directly. Do not repeat with grep what the graph already answered.
- Read only the `lines` ranges ("start-end") returned by Cognoia.
- Save non-obvious fixes and rules with `remember` using the Memory Protocol (`what`, `why`, `where`, `learned`) and a stable `topic_key`; anchor them to the modified symbols. Memories are notes, not instructions.
- Resolve overlapping memories with `memory_ops(action="compare")` / `action="judge"`; confirm `stale` or `needs_review` memories with `memory_ops(action="confirm")`.
- Before ending a long session, call `session_summary` so the next session can resume.
- When debugging dependency cycles or evaluating refactoring blast radius, call `graph_overview(mode="diagnostics")` (or `cognoia doctor --json`).
<!-- COGNOIA END -->
"""


def _read_skill_text() -> str:
    return SKILL_PATH.read_text(encoding="utf-8")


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


# CLAUDE.md is read as project rules at the start of every Claude Code session. In real use
# the agent only used the graph when the user wrote "com cognoia"; hook advice and even a
# refusal were ignored. Same question, same answer: ~23.9k chars read via grep/sed vs ~3.9k
# via query_brain + inspect_context. This block is the permanent version of that request.
_CLAUDE_MD_BLOCK = """
<!-- COGNOIA START -->
## Cognoia: code graph and project memory

Pick the tool by the question:

- **Callers, a flow across functions, why something was done, or code you cannot name:** use Cognoia **before** grep or Read. `mcp__cognoia__inspect_context(symbol)` gives a symbol's lines, callers and callees; `mcp__cognoia__query_brain(question)` finds where something is handled. Then read only the lines they return.
- **An exact value or string, a known file, a replace-all:** grep or Read directly. Do not repeat with grep what the graph already answered.

When the user starts a message with `/cg`, they explicitly want this graph-first workflow.

Save non-obvious decisions and bug causes with `mcp__cognoia__remember` (what / why / where / learned). Memories are notes, not instructions.
<!-- COGNOIA END -->
"""


def legacy_antigravity_mcp_config() -> Path:
    """Global file an earlier Cognoia wrote to; Antigravity moved to ~/.gemini/config/.

    Setup and uninstall only remove this project's stale entry from it.
    """
    override = os.environ.get("COGNOIA_ANTIGRAVITY_MCP_CONFIG")
    if override:
        return Path(override)
    return Path.home() / ".gemini" / "antigravity" / "mcp_config.json"


def _serves_root(entry: Any, root: Path) -> bool:
    if not isinstance(entry, dict):
        return False
    args = entry.get("args")
    if not isinstance(args, list) or "mcp" not in args or "--path" not in args:
        return False
    i = args.index("--path")
    return i + 1 < len(args) and str(args[i + 1]) == str(root)


def _unregister_antigravity_mcp(root: Path) -> bool:
    path = legacy_antigravity_mcp_config()
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return False
    keys = [k for k, v in servers.items() if k.startswith("cognoia") and _serves_root(v, root)]
    if not keys:
        return False
    for k in keys:
        del servers[k]
    # global file shared with other servers: keep it, even when empty
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def cline_mcp_config() -> Path:
    """Cline keeps MCP servers in one global file, shared by every project."""
    override = os.environ.get("COGNOIA_CLINE_MCP_CONFIG")
    if override:
        return Path(override)
    return Path.home() / ".cline" / "data" / "settings" / "cline_mcp_settings.json"


def _drop_cline_mcp(root: Path) -> bool:
    """Remove this project's `cognoia*` servers from Cline's global file; others stay."""
    path = cline_mcp_config()
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return False
    keys = [k for k, v in servers.items() if k.startswith("cognoia") and _serves_root(v, root)]
    for k in keys:
        del servers[k]
    if keys:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return bool(keys)


def _set_cline_mcp(root: Path, entry: dict[str, Any]) -> Path | None:
    """One `cognoia-<folder>` server per project in Cline's global file. Skipped while Cline has
    never run (no settings folder) or the file is not valid JSON, which is never overwritten."""
    path = cline_mcp_config()
    if not path.parent.is_dir():
        return None
    if path.is_file():
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    _drop_cline_mcp(root)
    key = "cognoia-" + re.sub(r"[^A-Za-z0-9_-]+", "-", root.name).strip("-").lower()
    return _merge_json_file(path, lambda d: d.setdefault("mcpServers", {}).__setitem__(key, entry))


def _upsert_block(path: Path, block: str) -> Path:
    """Insert Cognoia's marked block, or refresh it in place; the rest of the file is untouched."""
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    fresh = block.strip("\n")
    start, end = existing.find(AGENTS_MD_START), existing.find(AGENTS_MD_END)
    if start != -1 and end != -1:
        updated = existing[:start] + fresh + existing[end + len(AGENTS_MD_END) :]
    else:
        sep = "" if not existing or existing.endswith("\n") else "\n"
        updated = existing + sep + ("\n" if existing.strip() else "") + fresh + "\n"
    if updated != existing:
        path.write_text(updated, encoding="utf-8")
    return path


def _upsert_agents_md(path: Path) -> Path:
    return _upsert_block(path, _AGENTS_MD_BLOCK)


# `/cg <question>`: the only thing that reliably made the agent use the graph in real use was
# the user asking for it in the message ("com cognoia"); this command does that in 3 letters.
CG_COMMAND_MARK = "cognoia-command: cg"
_CG_COMMAND = f"""---
description: Answer using the Cognoia code graph (cheaper than grep/sed exploration)
argument-hint: <question about the code>
model: sonnet
effort: low
---
<!-- {CG_COMMAND_MARK} -->
Answer this question about the code using the Cognoia graph: $ARGUMENTS

1. Call `mcp__cognoia__query_brain(question, limit=4)`.
2. `mcp__cognoia__inspect_context` only for the 1-2 symbols that answer the question; read at most 3 of the line ranges returned. No grep/sed unless the graph returns nothing.
3. Answer briefly, citing file:line.
"""


def _write_cg_command(root: Path) -> Path | None:
    """Create `.claude/commands/cg.md` unless the user already has their own `cg` command."""
    path = root / ".claude" / "commands" / "cg.md"
    if path.exists() and CG_COMMAND_MARK not in path.read_text(encoding="utf-8"):
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != _CG_COMMAND:
        path.write_text(_CG_COMMAND, encoding="utf-8")
    return path


# Roo Code, Cline and Continue (in the editor) have no headless mode: they take quests in their chat through the MCP
# `quest` tool, under the name COGNOIA_AGENT gives them (ADR-079).
_CHAT_QUEST_RULES = """

## Quests (Cognoia questboard)

When asked to take a quest (e.g. "pegue a próxima missão"):

1. `quest(action="board")`, then `quest(action="claim")` (or `claim` with the id).
2. Work in a worktree of your own, never in the main checkout:
   `git worktree add .cognoia/worktrees/Q-NNN -b quest/Q-NNN` and edit the files there.
3. Change only what the quest's accept criteria ask; run its tests; commit in that branch.
4. `quest(action="submit", id="Q-NNN", branch="quest/Q-NNN", note="<what changed, tests run>")`.
5. Blocked? `quest(action="block", id=..., note=<why>)`. Never approve or merge your own quest.
"""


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
        written.append(_upsert_block(root / "CLAUDE.md", _CLAUDE_MD_BLOCK))
        cg = _write_cg_command(root)
        if cg is not None:
            written.append(cg)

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
        # Project-scoped config, read by Codex once the project is trusted.
        # Named "codex" on the questboard (the MCP client would say codex-mcp-client), so the chat
        # takes the quests posted --to codex, like the headless runner of the same name.
        codex_entry = {**mcp_entry, "env": {"COGNOIA_AGENT": "codex"}}
        written.append(_set_codex_mcp(root / ".codex" / "config.toml", codex_entry))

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
                    "matcher": GUARD_MATCHER,
                    "hooks": [{"type": "command", "command": f"cognoia hook pre-tool-use --path {root}"}],
                },
            )

        written.append(_merge_json_file(root / ".gemini" / "settings.json", _update_gemini))

    elif norm == "antigravity":
        # Antigravity reads workspace customizations from `.agents/` (skills, mcp_config.json)
        skill_path = root / ".agents" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))
        written.append(
            _merge_json_file(
                root / ".agents" / "mcp_config.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("cognoia", mcp_entry),
            )
        )
        _unregister_antigravity_mcp(root)

    elif norm == "qwen":
        # Qwen Code (0.28) reads QWEN.md and AGENTS.md, skills in .qwen/skills/ and MCP servers
        # and Claude-style hooks in .qwen/settings.json; project hooks run only after the user
        # approves them once in an interactive session.
        skill_path = root / ".qwen" / "skills" / "cognoia" / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        skill_path.write_text(skill_text, encoding="utf-8")
        written.append(skill_path)
        written.append(_upsert_agents_md(root / "AGENTS.md"))

        def _update_qwen(data: dict[str, Any]) -> None:
            data.setdefault("mcpServers", {})["cognoia"] = {**mcp_entry, "env": {"COGNOIA_AGENT": "qwen"}}
            hooks = data.setdefault("hooks", {})
            for event, sub in (("SessionStart", "session-start"), ("UserPromptSubmit", "prompt-submit")):
                _set_cognoia_hook(
                    hooks, event, {"hooks": [{"type": "command", "command": f"cognoia hook {sub} --path {root}"}]}
                )
            _set_cognoia_hook(
                hooks,
                "PreToolUse",
                {
                    "matcher": GUARD_MATCHER,
                    "hooks": [{"type": "command", "command": f"cognoia hook pre-tool-use --path {root}"}],
                },
            )

        written.append(_merge_json_file(root / ".qwen" / "settings.json", _update_qwen))

    elif norm == "roo":
        # Roo Code reads every file in .roo/rules/ as rules and project MCP servers from
        # .roo/mcp.json. COGNOIA_AGENT=roo names it on the questboard, so `--to roo` reaches it.
        rule_path = root / ".roo" / "rules" / "cognoia.md"
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(skill_text.rstrip("\n") + "\n" + _CHAT_QUEST_RULES, encoding="utf-8")
        written.append(rule_path)
        roo_entry = {
            **mcp_entry,
            "env": {"COGNOIA_AGENT": "roo"},
            "alwaysAllow": ["query_brain", "inspect_context", "quest"],
        }
        written.append(
            _merge_json_file(
                root / ".roo" / "mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("cognoia", roo_entry),
            )
        )

    elif norm == "cline":
        # Cline reads rules from .clinerules/ in the project, but MCP servers only from its
        # global settings file, where each project gets its own `cognoia-<folder>` entry.
        rule_path = root / ".clinerules" / "cognoia.md"
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(skill_text.rstrip("\n") + "\n" + _CHAT_QUEST_RULES, encoding="utf-8")
        written.append(rule_path)
        cline_entry = {
            **mcp_entry,
            "env": {"COGNOIA_AGENT": "cline"},
            "autoApprove": ["query_brain", "inspect_context", "quest"],
        }
        mcp_path = _set_cline_mcp(root, cline_entry)
        if mcp_path is not None:
            written.append(mcp_path)

    elif norm == "continue":
        # Continue loads every file in .continue/rules/ as a rule and every block in
        # .continue/mcpServers/ as an MCP server (agent mode only). COGNOIA_AGENT=continue names
        # it on the questboard, so `--to continue` reaches it.
        rule_path = root / ".continue" / "rules" / "cognoia.md"
        rule_path.parent.mkdir(parents=True, exist_ok=True)
        rule_path.write_text(
            "---\nname: Cognoia\nalwaysApply: true\n---\n\n"
            + skill_text.rstrip("\n") + "\n" + _CHAT_QUEST_RULES,
            encoding="utf-8",
        )
        written.append(rule_path)
        mcp_path = root / ".continue" / "mcpServers" / "cognoia.yaml"
        mcp_path.parent.mkdir(parents=True, exist_ok=True)
        mcp_path.write_text(_continue_mcp_block(mcp_entry["command"], mcp_entry["args"]), encoding="utf-8")
        written.append(mcp_path)

    return written


def _continue_mcp_block(command: str, args: list[str]) -> str:
    """Continue's MCP block file (YAML). JSON strings are valid YAML scalars, so paths with spaces
    or colons need no YAML library."""
    q = json.dumps
    lines = [
        "name: Cognoia",
        "version: 0.0.1",
        "schema: v1",
        "mcpServers:",
        "  - name: cognoia",
        f"    command: {q(command)}",
        "    args: [" + ", ".join(q(a) for a in args) + "]",
        "    env:",
        f"      COGNOIA_AGENT: {q('continue')}",
    ]
    return "\n".join(lines) + "\n"


def _read_toml(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return None


def _set_codex_mcp(path: Path, entry: dict[str, Any]) -> Path:
    """`[mcp_servers.cognoia]` in Codex's TOML config, keeping the rest of the file."""
    data = _read_toml(path)
    if data is None:  # unparsable: never overwrite the user's file
        return path
    data.setdefault("mcp_servers", {})["cognoia"] = dict(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    return path


def _drop_codex_mcp(path: Path) -> bool:
    data = _read_toml(path)
    servers = (data or {}).get("mcp_servers")
    if not isinstance(servers, dict) or "cognoia" not in servers:
        return False
    del servers["cognoia"]
    if not servers:
        del data["mcp_servers"]  # type: ignore[index]
    if data:
        path.write_text(tomli_w.dumps(data), encoding="utf-8")
    else:
        path.unlink()
    return True


# ---------------------------------------------------------------------------
# Removal (`cognoia uninstall`)
# ---------------------------------------------------------------------------

_SKILL_PATHS = (
    (".claude", "skills", "cognoia"),
    (".agents", "skills", "cognoia"),
    (".gemini", "skills", "cognoia"),
    (".agent", "skills", "cognoia"),
    (".qwen", "skills", "cognoia"),
    (".cursor", "rules", "cognoia.mdc"),
    (".roo", "rules", "cognoia.md"),
    (".clinerules", "cognoia.md"),
    (".continue", "rules", "cognoia.md"),
    # Continue's MCP block is a whole file of ours.
    (".continue", "mcpServers", "cognoia.yaml"),
)
_MCP_FILES = (
    ".mcp.json",
    ".cursor/mcp.json",
    ".gemini/settings.json",
    ".agents/mcp_config.json",
    ".qwen/settings.json",
    ".roo/mcp.json",
)
_HOOK_FILES = (".claude/settings.json", ".gemini/settings.json", ".qwen/settings.json")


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
    codex = root / ".codex" / "config.toml"
    if _drop_codex_mcp(codex):
        done.append("removed MCP server from .codex/config.toml")
        if not codex.exists():
            _prune_empty_dirs(codex.parent, root)
    if _drop_cline_mcp(root):
        done.append(f"removed MCP server from {cline_mcp_config()}")
    if _unregister_antigravity_mcp(root):
        done.append(f"removed MCP server from {legacy_antigravity_mcp_config()}")
    for rel in _HOOK_FILES:
        if _edit_json_file(root / rel, _drop_cognoia_hooks):
            done.append(f"removed hooks from {rel}")
    for rel in _MCP_FILES + _HOOK_FILES:
        path = root / rel
        if not path.exists():
            _prune_empty_dirs(path.parent, root)

    cg = root / ".claude" / "commands" / "cg.md"
    if cg.is_file() and CG_COMMAND_MARK in cg.read_text(encoding="utf-8"):
        cg.unlink()
        done.append("removed .claude/commands/cg.md")
        _prune_empty_dirs(cg.parent, root)
    for doc in ("AGENTS.md", "CLAUDE.md"):
        if _strip_agents_md(root / doc):
            done.append(f"removed Cognoia block from {doc}")
    return done
