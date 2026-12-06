"""Unified hook dispatcher: SessionStart, UserPromptSubmit, and PreToolUse hook-guard."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from syngraph.config import load_config, syngraph_dir
from syngraph.git_bridge.diff import get_git_context
from syngraph.memory_engine.embeddings import EmbedderProtocol, get_embedder
from syngraph.memory_engine.lifecycle import latest_session_summary
from syngraph.memory_engine.protocol import SESSION_KIND
from syngraph.memory_engine.retriever import HybridRetriever
from syngraph.storage.db import SynGraphDB


def estimate_tokens(text: str) -> int:
    """Conservative token estimator (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def truncate_to_token_budget(text: str, max_tokens: int) -> str:
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 3)].rstrip() + "..."


def _session_state_path(repo_root: Path) -> Path:
    return syngraph_dir(repo_root) / "session_state.json"


def _load_session_state(repo_root: Path) -> dict[str, Any]:
    path = _session_state_path(repo_root)
    if not path.exists():
        return {"graph_queried": False, "read_counts": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"graph_queried": False, "read_counts": {}}


def _save_session_state(repo_root: Path, state: dict[str, Any]) -> None:
    path = _session_state_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")


HANDOFF_TOKEN_BUDGET = 300


def handle_session_start(repo_root: Path, source: str = "startup") -> dict[str, Any]:
    """Build SessionStart context (status <=200 tokens + last handoff <=300 tokens).

    `source` is Claude Code's SessionStart source (`startup`, `resume`, `clear`, `compact`).
    The session-tracking state is only reset for a genuinely new session.
    """
    root = repo_root.resolve()
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    if source in ("startup", "clear"):
        _save_session_state(root, {"graph_queried": False, "read_counts": {}})

    with SynGraphDB(root, config=cfg, enable_vec=False) as db:
        s = db.stats(branch=git_ctx.branch)
        globals_active = [
            m
            for m in db.list_memories(statuses=["active"], branch=git_ctx.branch)
            if m.scope == "global" and m.kind != SESSION_KIND
        ]
        handoff = latest_session_summary(db, git_ctx.branch)

    lines = [
        f"[SynGraph] branch={git_ctx.branch} nodes={s['nodes']} active_memories={s['memories_active']}",
    ]
    if s["memories_stale"] > 0:
        lines.append(
            f"ALERT: {s['memories_stale']} stale/needs_review memories pending (`memory_ops` / `syngraph stale`)."
        )
    if 0 < len(globals_active) < 5:
        lines.append("Global rules:")
        for mem in globals_active:
            lines.append(f"- {mem.title}: {mem.body[:80]}")

    text = truncate_to_token_budget("\n".join(lines), cfg.token_budget_session)
    if handoff is not None:
        when = handoff.created_at[:16].replace("T", " ")
        header = (
            "[SynGraph] Context restored after compaction — last handoff"
            if source == "compact"
            else "[SynGraph] Last session handoff"
        )
        text += "\n" + truncate_to_token_budget(
            f"{header} ({when} UTC):\n{handoff.body}", HANDOFF_TOKEN_BUDGET
        )
    tok = estimate_tokens(text)
    with SynGraphDB(root, config=cfg, enable_vec=False) as db:
        db.record_telemetry("session_start", tokens_delivered=tok, baseline_tokens=tok, tokens_saved_est=0)
    return {"text": text, "tokens": tok}


def handle_prompt_submit(
    repo_root: Path,
    prompt: str,
    *,
    embedder: EmbedderProtocol | None = None,
) -> dict[str, Any]:
    """Fast-path recall (<30ms FTS5+sparse) injecting <=300 tokens only on STRONG matches."""
    root = repo_root.resolve()
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    active_embedder = embedder if embedder is not None else get_embedder(cfg)

    with SynGraphDB(root, config=cfg, enable_vec=False) as db:
        retriever = HybridRetriever(db, embedder=active_embedder)
        res = retriever.fast_prompt_recall(prompt, branch=git_ctx.branch, limit=3)

        if res.confidence != "STRONG" or not res.hits:
            db.record_telemetry(
                "prompt_recall",
                tokens_delivered=0,
                baseline_tokens=0,
                tokens_saved_est=0,  # nothing injected, nothing measurably saved
                gated_skip=1,
            )
            return {"inject": False, "confidence": res.confidence, "text": "", "tokens": 0}

        lines = ["[SynGraph Recall]"]
        for hit in res.hits[:3]:
            loc = f" ({hit.file_path}:{hit.start_line}-{hit.end_line})" if hit.file_path else ""
            lines.append(f"- [{hit.entity_type}] {hit.title}{loc}: {hit.summary[:100]}")

        text = truncate_to_token_budget("\n".join(lines), cfg.token_budget_prompt)
        tok = estimate_tokens(text)
        hit_files = [h.file_path for h in res.hits[:3] if h.file_path]
        baseline = max(tok, db.estimate_files_tokens(hit_files)) if hit_files else tok
        db.record_telemetry("prompt_recall", tokens_delivered=tok, baseline_tokens=baseline)
        return {
            "inject": True,
            "confidence": res.confidence,
            "text": text,
            "tokens": tok,
        }


def handle_pre_tool_use(
    repo_root: Path,
    tool_name: str,
    tool_input: dict[str, Any],
) -> dict[str, Any]:
    """Hook-guard steering broad exploratory searches toward `query_brain` / `inspect_context`."""
    root = repo_root.resolve()
    state = _load_session_state(root)
    graph_queried = bool(state.get("graph_queried", False))

    if tool_name in ("Glob", "Grep") and not graph_queried:
        with SynGraphDB(root, enable_vec=False) as db:
            db.record_telemetry("hook_guard", guard_redirect=1)
        return {
            "decision": "advise",
            "reason": (
                "SynGraph: run `query_brain` or `inspect_context` before broad Glob/Grep "
                "exploration to locate symbols, line ranges, and historical rules first."
            ),
        }

    if tool_name == "Read":
        has_line_bounds = (
            tool_input.get("offset") is not None
            or tool_input.get("limit") is not None
            or tool_input.get("start_line") is not None
        )
        if has_line_bounds:
            return {"decision": "allow"}

        file_path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        counts: dict[str, int] = dict(state.get("read_counts", {}))
        prev_reads = counts.get(file_path, 0)
        counts[file_path] = prev_reads + 1
        state["read_counts"] = counts
        _save_session_state(root, state)

        if prev_reads >= 1 and not graph_queried:
            with SynGraphDB(root, enable_vec=False) as db:
                db.record_telemetry("hook_guard", guard_redirect=1)
            return {
                "decision": "advise",
                "reason": (
                    f"SynGraph: repeated full-file Read on `{file_path}` without graph lookup. "
                    "Call `inspect_context` to get exact symbol line ranges and anchored decisions."
                ),
            }

    return {"decision": "allow"}


def _context_output(event_name: str, text: str) -> str:
    """Claude Code only reads `additionalContext` inside `hookSpecificOutput`."""
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}},
        ensure_ascii=False,
    )


def dispatch_hook_stdin(repo_root: Path, event: str, raw_stdin: str) -> str:
    """Process JSON hook payload from stdin and emit hook-compatible JSON output."""
    payload: dict[str, Any] = {}
    if raw_stdin.strip():
        try:
            payload = json.loads(raw_stdin)
        except json.JSONDecodeError:
            payload = {"prompt": raw_stdin}

    if event == "session-start":
        res = handle_session_start(repo_root, str(payload.get("source") or "startup"))
        return _context_output("SessionStart", res["text"])

    if event == "prompt-submit":
        prompt = str(payload.get("prompt") or payload.get("user_prompt") or "")
        res = handle_prompt_submit(repo_root, prompt)
        if not res["inject"]:
            return json.dumps({})
        return _context_output("UserPromptSubmit", res["text"])

    if event == "pre-tool-use":
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        tool_input = payload.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            tool_input = {}
        res = handle_pre_tool_use(repo_root, tool_name, tool_input)
        if res["decision"] == "advise":
            return json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "additionalContext": res["reason"],
                    }
                },
                ensure_ascii=False,
            )
        return json.dumps({})

    raise ValueError(f"Unsupported hook event: {event}")
