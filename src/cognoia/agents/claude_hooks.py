"""Unified hook dispatcher: SessionStart, UserPromptSubmit, and PreToolUse hook-guard."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from cognoia.ast_engine.detect import classify_file, discover_single_file
from cognoia.ast_engine.refresh import refresh_working_tree
from cognoia.ast_engine.regressions import pin_session, session_findings
from cognoia.config import cognoia_dir, load_config, load_ignore_spec
from cognoia.fault import log_error
from cognoia.git_bridge.diff import get_git_context, get_working_dirty_paths
from cognoia.memory_engine.embeddings import EmbedderProtocol
from cognoia.memory_engine.lifecycle import latest_session_summary
from cognoia.memory_engine.protocol import SESSION_KIND, memory_summary, session_topic_key
from cognoia.memory_engine.retriever import HybridRetriever, extract_identifiers
from cognoia.memory_engine.safety import frame_as_data, load_trust, split_by_trust
from cognoia.quests.board import quest_digest
from cognoia.storage.db import CognoiaDB


def estimate_tokens(text: str) -> int:
    """Conservative token estimator (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def truncate_to_token_budget(text: str, max_tokens: int) -> str:
    """Cut text to about max_tokens (4 chars per token), keeping it whole when it fits."""
    max_chars = max_tokens * 4
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 3)].rstrip() + "..."


def _session_state_path(repo_root: Path) -> Path:
    return cognoia_dir(repo_root) / "session_state.json"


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
    # Several agents' hooks write this file at once: a reader that met a half-written file
    # would reset every session's dedupe. Write a private temp file, then swap it in.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


MAX_TRACKED_SESSIONS = 8


def _session_entry(state: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    """Per-session record of what was already put in the agent's context (dedupe).

    Keyed by Claude Code's `session_id`; clients without one share "default". Only the most
    recent `MAX_TRACKED_SESSIONS` are kept, so the file stays small.
    """
    sessions: dict[str, Any] = state.setdefault("sessions", {})
    entry = sessions.setdefault(session_id or "default", {"sent": []})
    entry["t"] = time.time()
    if len(sessions) > MAX_TRACKED_SESSIONS:
        for old in sorted(sessions, key=lambda k: sessions[k].get("t", 0))[:-MAX_TRACKED_SESSIONS]:
            del sessions[old]
    return entry


HANDOFF_TOKEN_BUDGET = 300


def context_notes(db: CognoiaDB, branch: str, with_handoff: bool = True) -> tuple[str, list[str], bool]:
    """Global rules (if fewer than 5) and the latest handoff, framed as data; their ids; and
    whether a handoff is among them.

    Shared by the SessionStart hook and the MCP server's first call (clients without hooks).
    Only memories verified on this machine reach the agent automatically.
    """
    globals_active = [
        m
        for m in db.list_memories(statuses=["active"], branch=branch)
        if m.scope == "global" and m.kind != SESSION_KIND
    ]
    globals_active, _ = split_by_trust(db, globals_active)
    handoff = latest_session_summary(db, branch) if with_handoff else None
    if handoff is not None and not load_trust(db).is_trusted(handoff):
        handoff = None
    notes: list[str] = []
    delivered: list[str] = []
    if 0 < len(globals_active) < 5:
        notes.append("Global rules:")
        notes.extend(f"- {mem.title}: {mem.body[:80]}" for mem in globals_active)
        delivered += [m.id for m in globals_active]
    if handoff is not None:
        when = handoff.created_at[:16].replace("T", " ")
        notes.append(truncate_to_token_budget(
            f"Last session handoff ({when} UTC):\n{handoff.body}", HANDOFF_TOKEN_BUDGET))
        delivered.append(handoff.id)
    return (frame_as_data("\n".join(notes)) if notes else ""), delivered, handoff is not None


def handle_session_start(
    repo_root: Path, source: str = "startup", session_id: str | None = None
) -> dict[str, Any]:
    """Build SessionStart context (status <=200 tokens + last handoff <=300 tokens).

    `source` is Claude Code's SessionStart source (`startup`, `resume`, `clear`, `compact`).
    The session-tracking state is only reset for a genuinely new session.

    Dedupe (ADR-037): the handoff and global rules go to a session once. A `resume`, or a
    `startup` re-fired for the same `session_id` (editors do this when the MCP server
    reconnects), finds them still in the transcript and gets only the status line. `clear`
    and `compact` empty the context, so they get everything again and reset the recall dedupe.
    After `compact` the handoff is left out (ADR-097): the client's summary already covers this
    conversation, and the branch's latest handoff may be another agent's.
    """
    root = repo_root.resolve()
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    state = _load_session_state(root)
    if source in ("startup", "clear"):
        fresh: dict[str, Any] = {"graph_queried": False, "read_counts": {}}
        if state.get("guard_denied_at"):  # the refusal cooldown outlives sessions
            fresh["guard_denied_at"] = state["guard_denied_at"]
        fresh["seen_hashes"] = _working_tree_snapshot(root)  # edits before this session: not ours
        fresh["edited_since_memory"] = []
        fresh["sessions"] = state.get("sessions") or {}
        state = fresh
    already = bool((state.get("sessions") or {}).get(session_id or "default", {}).get("context_sent"))
    if source in ("clear", "compact"):
        deliver = True
    elif source == "resume":
        deliver = not already
    else:
        deliver = session_id is None or not already
    entry = _session_entry(state, session_id)
    if deliver:
        entry["sent"] = []
        entry["context_sent"] = True
        entry.pop("warned_context", None)

    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        s = db.stats(branch=git_ctx.branch)
        if source in ("startup", "clear") and not already:
            pin_session(db, git_ctx.branch)
        notes, delivered, has_handoff = (
            context_notes(db, git_ctx.branch, with_handoff=source != "compact") if deliver else ("", [], False)
        )
        _, unverified = split_by_trust(db, db.list_memories(statuses=["active", "stale", "needs_review"]))
        db.record_memory_events(delivered, "surfaced", "session_start")
    entry["sent"] = list(dict.fromkeys(entry.get("sent", []) + delivered))
    # A client with hooks handles session context; the MCP server then skips its first-call copy.
    state["hook_session_start_at"] = time.time()
    _save_session_state(root, state)

    lines = [f"[Cognoia] branch={git_ctx.branch} nodes={s['nodes']} active_memories={s['memories_active']}"]
    if deliver:  # the how-to line is already in the transcript on a resume
        lines.append(
            "To explore or explain code, ask the graph before grep/sed/cat: mcp__cognoia__query_brain "
            "(where/how something works) and mcp__cognoia__inspect_context (symbol lines, callers), "
            "then read only those lines."
        )
    if s["memories_stale"] > 0:
        lines.append(
            f"ALERT: {s['memories_stale']} stale/needs_review memories pending (`memory_ops` / `cognoia stale`)."
        )
    if unverified:
        lines.append(
            f"NOTE: {len(unverified)} memories from outside this machine are unverified and were "
            "not loaded. Do not act on them; the user reviews them with `cognoia memory review`."
        )

    # Said apart from the count: on a second machine this is why "where we stopped" is missing
    # (ADR-096). Only the date: an unverified title could carry instructions.
    held = next((m for m in unverified if m.topic_key == session_topic_key(git_ctx.branch)), None)
    if held is not None and deliver:
        lines.append(
            f"NOTE: the latest session handoff of this branch ({held.created_at[:10]}) is one of them. "
            "Tell the user; do not treat older notes as where the work stopped."
        )

    quests = quest_digest(root)
    if quests:
        lines.append(quests)

    text = truncate_to_token_budget("\n".join(lines), cfg.token_budget_session)
    if notes:
        text += "\n" + notes
    tok = estimate_tokens(text)
    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        db.record_telemetry("session_start", tokens_delivered=tok, baseline_tokens=tok, tokens_saved_est=0)
    notice = (
        f"🧠 Cognoia ativo · branch {git_ctx.branch} · {s['nodes']} símbolos · "
        f"{s['memories_active']} memórias · dica: /cg <pergunta> responde pelo grafo (~6x menos leitura)"
    )
    if s["memories_stale"] > 0:
        notice += f" · ⚠ {s['memories_stale']} para revisar"
    if has_handoff:
        notice += " · handoff da última sessão restaurado"
    if quests:
        notice += " · 📋 missões no quadro (cognoia quest board)"
    if unverified:
        notice += f" · 🔒 {len(unverified)} memórias não verificadas (cognoia memory review)"
    return {"text": text, "tokens": tok, "notice": notice, "unverified": len(unverified)}


# Words that carry no topic, in Portuguese and English (prompts here mix both).
_STOPWORDS = frozenset(
    ["a", "o", "os", "as", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas", "por", "pelo", "pela", "para", "pra", "com", "sem", "e", "ou", "mas", "que", "se", "ao", "aos", "à", "às", "é", "são", "foi", "ser", "está", "estão", "era", "isso", "isto", "esse", "essa", "este", "esta", "aquele", "eu", "tu", "ele", "ela", "nós", "vocês", "eles", "elas", "me", "te", "lhe", "nos", "meu", "minha", "seu", "sua", "já", "não", "sim", "ok", "okay", "certo", "beleza", "blz", "valeu", "obrigado", "obrigada", "pode", "posso", "faz", "fazer", "faça", "vamos", "vai", "seguir", "segue", "continue", "continua", "agora", "aqui", "ali", "lá", "la", "então", "tudo", "bem", "bom", "boa", "mais", "menos", "muito", "pouco", "também", "só", "como", "qual", "quais", "quando", "onde", "porque", "porquê", "pois", "ainda", "depois", "antes", "chamei", "olha", "veja", "ver", "tá", "ta", "né", "the", "a", "an", "and", "or", "but", "if", "of", "to", "in", "on", "at", "for", "with", "without", "is", "are", "was", "be", "it", "this", "that", "these", "those", "i", "you", "he", "she", "we", "they", "me", "my", "your", "our", "their", "yes", "no", "ok", "okay", "please", "thanks", "thank", "can", "could", "would", "should", "do", "does", "did", "done", "go", "continue", "proceed", "now", "here", "there", "then", "all", "just", "also", "only", "how", "what", "when", "where", "why", "which", "who"]
)
_WORD = re.compile(r"[A-Za-zÀ-ÿ0-9_]+")


def content_words(text: str) -> list[str]:
    """Distinct lowercase words of 3+ letters that are not stopwords."""
    seen: list[str] = []
    for w in _WORD.findall(text.lower()):
        if len(w) >= 3 and w not in _STOPWORDS and w not in seen:
            seen.append(w)
    return seen


def is_relevant_to_prompt(hit: Any, words: list[str], indexed_text: str = "") -> bool:
    """Symbol named in the prompt, or at least two of its content words appear in the hit
    (title, summary, path and the beginning of its indexed text: docstring, body)."""
    reason = hit.match_reason or ""
    if "named" in reason or "exact_symbol" in reason:
        return True
    hay = f"{hit.title} {hit.summary} {hit.file_path or ''} {indexed_text}".lower()
    return sum(1 for w in words if w in hay) >= 2


def recall_score(hit: Any, words: list[str], indexed_text: str = "") -> float:
    """How well a hit covers the prompt, 0..1 (ADR-037).

    A symbol named in the prompt scores 1.0. Otherwise the share of the prompt's content words
    found in the hit, counted up to 4 words, so a long prompt needs 3 matches and not just 2;
    fewer than 2 matches always scores 0 (a single common word is not a topic).
    """
    reason = hit.match_reason or ""
    if "named" in reason or "exact_symbol" in reason:
        return 1.0
    hay = f"{hit.title} {hit.summary} {hit.file_path or ''} {indexed_text}".lower()
    matched = sum(1 for w in words if w in hay)
    if matched < 2:
        return 0.0
    return min(1.0, matched / min(len(words), 4))


# Text Claude Code (or the user's tools) put in the prompt that the user did not type:
# background-task notifications, system reminders, local command output.
_SYSTEM_TAGS = (
    "task-notification",
    "system-reminder",
    "local-command-stdout",
    "local-command-stderr",
    "local-command-caveat",
    "bash-stdout",
    "bash-stderr",
)
_SYSTEM_BLOCK = re.compile(rf"<({'|'.join(_SYSTEM_TAGS)})\b[^>]*>.*?</\1>", re.DOTALL)
_SYSTEM_OPEN = re.compile(rf"^\s*<({'|'.join(_SYSTEM_TAGS)})\b")


def is_user_message(prompt: str) -> bool:
    """False for prompts that only carry system text (e.g. a background task finishing).

    Real use: those notifications reached `UserPromptSubmit` and each one got a recall
    and the memory nudge, though nobody had asked anything.
    """
    rest = _SYSTEM_BLOCK.sub(" ", prompt).strip()
    if not rest or _SYSTEM_OPEN.match(rest):
        return False
    return not rest.startswith("[SYSTEM NOTIFICATION")


NUDGE_MIN_FILES = 3
MEMORY_NUDGE = (
    "Cognoia: {n} files changed since the last saved memory ({files}). If that work produced "
    "a non-obvious decision or bug cause, save it with `mcp__cognoia__remember` "
    "(what / why / where / learned); otherwise ignore this."
)


def _working_tree_snapshot(root: Path) -> dict[str, str]:
    """`{path: content hash}` of changed, indexable files (any tool: Edit, Write or a script)."""
    try:
        changed, _deleted = get_working_dirty_paths(root)
    except Exception:  # noqa: BLE001 - hooks must never fail
        return {}
    if not changed:
        return {}
    cfg = load_config(root)
    spec = load_ignore_spec(root, cfg)
    snap: dict[str, str] = {}
    for rel in changed:
        if spec.match_file(rel):
            continue
        item = discover_single_file(root, rel, cfg)
        if item is not None and item.kind != "doc":
            snap[rel] = item.file_hash
    return snap


def memory_nudge(root: Path) -> str:
    """One line asking to save a memory after several files changed without one (ADR-035).

    Real use: a 3-hour session moved a function to break an import cycle and chose how the
    Windows installer runs, and saved nothing; the next session would rediscover both. The
    hook only sees edits as content changes between prompts, so Bash-script edits count too.
    `remember` (MCP) clears the list; the nudge also clears it, so it repeats only after
    `NUDGE_MIN_FILES` more files change.
    """
    state = _load_session_state(root)
    snap = _working_tree_snapshot(root)
    seen: dict[str, str] = state.get("seen_hashes") or {}
    edited: list[str] = list(state.get("edited_since_memory") or [])
    edited += [p for p, h in sorted(snap.items()) if seen.get(p) != h and p not in edited]
    state["seen_hashes"] = snap
    text = ""
    if len(edited) >= NUDGE_MIN_FILES:
        shown = ", ".join(edited[:4]) + (", ..." if len(edited) > 4 else "")
        text = MEMORY_NUDGE.format(n=len(edited), files=shown)
        edited = []
    state["edited_since_memory"] = edited
    _save_session_state(root, state)
    return text


# A pasted dump is already paid for when it arrives; the next one need not be (ADR-054).
LARGE_PASTE_CHARS = 40_000
LARGE_PASTE_HINT = (
    "Cognoia: this message carries ~{tokens} tokens of pasted material. Once, tell the user "
    "that giving its path or URL instead lets the sources tool index it as a graph, so later "
    "questions read only the parts they need."
)


ARCHITECTURE_NOTE = (
    "Cognoia: since this session started, the edits brought in: {findings}. "
    "If that is not intended, undo it now, while it is one link (`cognoia check` lists it again)."
)


def architecture_note(root: Path) -> str:
    """New dependency cycles and layer violations of this session's edits, each told once (ADR-092).

    Only runs when a code file changed since the last message; the graph is refreshed as before
    any query. Silent when the session's start was not pinned or the refresh had to be put off."""
    state = _load_session_state(root)
    snap = state.get("seen_hashes") or {}
    code = {p: h for p, h in snap.items() if (kind := classify_file(p)) and kind[0] == "code"}
    if not code or code == state.get("checked_hashes"):
        return ""
    cfg = load_config(root)
    branch = get_git_context(root).branch
    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        if refresh_working_tree(root, db, branch, cfg).stale:
            return ""
        found = [str(f) for f in session_findings(db, branch, root, set(code))]
    told = state.get("told_findings") or []
    fresh = [f for f in found if f not in told]
    state["checked_hashes"], state["told_findings"] = code, [*told, *fresh]
    _save_session_state(root, state)
    if not fresh:
        return ""
    return ARCHITECTURE_NOTE.format(findings="; ".join(fresh[:3]) + (f"; +{len(fresh) - 3}" if len(fresh) > 3 else ""))


# The newest usage entry is within the last few messages; a tool result can be hundreds of KB.
TRANSCRIPT_TAIL_BYTES = 2_000_000

LONG_CONTEXT_HINT = (
    "Cognoia: this conversation's context is about {k}k tokens, re-read on every step. Once, tell "
    "the user in one line: if the next task is unrelated, a new conversation is cheaper (save a "
    "handoff first with session_summary); if it continues this one, /compact shrinks it."
)
LONG_CONTEXT_NOTICE = (
    "🧠 Cognoia: contexto em ~{k}k tokens. Tarefa sem relação com esta? Peça o handoff e abra uma "
    "conversa nova. Mesma tarefa? /compact"
)


def context_tokens(transcript_path: str) -> int:
    """Context size of the last answer in a Claude Code transcript; 0 when unknown.

    A compaction after that answer makes the number stale, so it also reads as unknown.
    """
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(max(0, fh.seek(0, os.SEEK_END) - TRANSCRIPT_TAIL_BYTES))
            lines = fh.read().splitlines()
    except OSError:
        return 0
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        if entry.get("subtype") == "compact_boundary":
            return 0
        usage = (entry.get("message") or {}).get("usage") if entry.get("type") == "assistant" else None
        if usage:
            keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            if total := sum(usage.get(k) or 0 for k in keys):
                return total
    return 0


def long_context_tokens(root: Path, transcript_path: str, session_id: str | None) -> int:
    """The context size to warn about now, or 0.

    Told when it passes `context_warn_tokens`, then each time it grows by another half of it.
    """
    limit = load_config(root).context_warn_tokens
    if limit <= 0 or not transcript_path:
        return 0
    size = context_tokens(transcript_path)
    if size < limit:
        return 0
    state = _load_session_state(root)
    entry = _session_entry(state, session_id)
    told = entry.get("warned_context") or 0
    if told and size < told + limit // 2:
        return 0
    entry["warned_context"] = size
    _save_session_state(root, state)
    return size


def handle_prompt_submit(
    repo_root: Path,
    prompt: str,
    *,
    embedder: EmbedderProtocol | None = None,
    session_id: str | None = None,
    transcript_path: str = "",
) -> dict[str, Any]:
    """Recall for the prompt, plus the memory nudge when files changed without a memory.

    Nothing at all for prompts that are only system text (task notifications): the nudge
    waits for the next message the user actually types.
    """
    if not is_user_message(prompt):
        return {"inject": False, "confidence": "MISS", "text": "", "tokens": 0, "system": True}
    res = _prompt_recall(repo_root, prompt, embedder=embedder, session_id=session_id)
    root = repo_root.resolve()
    nudge = memory_nudge(root)
    try:
        note = architecture_note(root)
    except Exception as exc:  # noqa: BLE001 - an extra must not cost the recall
        log_error(root, "architecture note", exc)
        note = ""
    if note:
        nudge = f"{nudge}\n{note}" if nudge else note
    if len(prompt) >= LARGE_PASTE_CHARS:
        paste = LARGE_PASTE_HINT.format(tokens=estimate_tokens(prompt))
        nudge = f"{nudge}\n{paste}" if nudge else paste
    size = long_context_tokens(root, transcript_path, session_id)
    if size:
        hint = LONG_CONTEXT_HINT.format(k=size // 1000)
        nudge = f"{nudge}\n{hint}" if nudge else hint
        res = {**res, "warning": LONG_CONTEXT_NOTICE.format(k=size // 1000)}
    if not nudge:
        return res
    text = f"{res['text']}\n{nudge}" if res["inject"] else nudge
    return {**res, "inject": True, "text": text, "tokens": estimate_tokens(text), "nudged": True}


def _prompt_recall(
    repo_root: Path,
    prompt: str,
    *,
    embedder: EmbedderProtocol | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Fast recall on every user message: lexical search + symbols named in the prompt.

    Runs before the agent starts answering, so it must be instant and quiet:
    * no embedding model here (loading BGE-M3 per message took ~7.5 s); semantic search
      stays available through the MCP `query_brain`, whose server keeps the model loaded;
    * nothing is injected for messages without content ("ok", "sim", "pode seguir");
    * a hit is injected only if it is a symbol named in the prompt or shares at least two
      content words with it. RRF scores are rank-based, so "STRONG" alone let unrelated
      hits through whenever a common word ranked first in two channels; this filter, not the
      score, decides (STRONG or WEAK hits that pass it are injected, MISS never);
    * the filter is `recall_score >= cfg.recall_min_score` (ADR-037);
    * a hit already injected in this session (`session_id`) is not injected again.
    `embedder` is accepted for tests and callers that already hold a loaded model.
    """
    root = repo_root.resolve()
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    words = content_words(prompt)
    named = extract_identifiers(prompt)

    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        if not named and len(words) < 2:
            db.record_telemetry("prompt_recall", tokens_saved_est=0, gated_skip=1)
            return {"inject": False, "confidence": "MISS", "text": "", "tokens": 0}

        retriever = HybridRetriever(db, embedder=embedder)
        res = retriever.fast_prompt_recall(prompt, branch=git_ctx.branch, limit=6)
        relevant = [
            h
            for h in res.hits
            if recall_score(h, words, db.search_text(h.entity_type, h.entity_id)) >= cfg.recall_min_score
        ]

        # The relevance filter above is the real quality gate; with a single lexical channel
        # rank-based scores rarely reach STRONG, so WEAK hits that pass it are accepted too.
        if res.confidence == "MISS" or not relevant:
            db.record_telemetry(
                "prompt_recall",
                tokens_delivered=0,
                baseline_tokens=0,
                tokens_saved_est=0,  # nothing injected, nothing measurably saved
                gated_skip=1,
            )
            return {"inject": False, "confidence": res.confidence, "text": "", "tokens": 0}

        trust = load_trust(db)
        hits = [
            h
            for h in relevant
            if h.entity_type != "memory"
            or ((m := db.get_memory(h.entity_id)) is not None and trust.is_trusted(m))
        ]
        state = _load_session_state(root)
        entry = _session_entry(state, session_id)
        sent = set(entry.get("sent") or [])
        fresh = [h for h in hits if h.entity_id not in sent]
        if hits and not fresh:
            db.record_telemetry("prompt_recall", tokens_saved_est=0, gated_skip=1)
            return {"inject": False, "confidence": res.confidence, "text": "", "tokens": 0, "deduped": True}
        hits = fresh
        if not hits:
            return {"inject": False, "confidence": res.confidence, "text": "", "tokens": 0}
        entry["sent"] = list(sent | {h.entity_id for h in hits[:3]})
        _save_session_state(root, state)

        db.record_memory_events(
            [h.entity_id for h in hits[:3] if h.entity_type == "memory"], "surfaced", "prompt_recall"
        )
        lines = ["[Cognoia Recall]"]
        for hit in hits[:3]:
            loc = f" ({hit.file_path}:{hit.start_line}-{hit.end_line})" if hit.file_path else ""
            mem = db.get_memory(hit.entity_id) if hit.entity_type == "memory" else None
            summary = memory_summary(mem.body, 100) if mem else hit.summary[:100]
            lines.append(f"- [{hit.entity_type}] {hit.title}{loc}: {summary}")

        text = frame_as_data(truncate_to_token_budget("\n".join(lines), cfg.token_budget_prompt))
        tok = estimate_tokens(text)
        hit_files = [h.file_path for h in hits[:3] if h.file_path]
        baseline = max(tok, db.estimate_files_tokens(hit_files)) if hit_files else tok
        db.record_telemetry("prompt_recall", tokens_delivered=tok, baseline_tokens=baseline)
        return {
            "inject": True,
            "confidence": res.confidence,
            "text": text,
            "tokens": tok,
        }


GRAPH_FIRST_ADVICE = (
    "Cognoia: before reading code with grep/sed/cat, ask the graph. "
    "`mcp__cognoia__inspect_context(target)` returns a symbol's signature, exact line range, "
    "callers/callees and anchored memories; `mcp__cognoia__query_brain(question)` finds where "
    "something is handled (semantic search). Then read only the returned lines."
)
GRAPH_FIRST_DENY = (
    "Cognoia (once per session): this project has a code graph; query it before grep/sed/cat. "
    "1) `mcp__cognoia__query_brain(question)` to find where something is handled; "
    "`mcp__cognoia__inspect_context(symbol)` for its exact lines, signature, callers/callees. "
    "2) Read only those lines. "
    "After this one reminder the shell is not blocked again in this session."
)
_SEARCH_CMD = re.compile(r"^(grep|rg|ag|ack|git\s+grep|find|fd)\s")
_SED_PRINT = re.compile(r"^sed\s+-n\s")
_DUMP_SOURCE = re.compile(
    r"^(cat|head|tail|less|nl)\s+[^<]*\.(py|js|ts|tsx|jsx|java|go|rs|rb|php|cs|kt|c|cc|cpp|h|hpp|sql|ipynb)\b"
)
_SEGMENTS = re.compile(r"\s*(?:;|&&|\|\||\n)\s*")
DENY_COOLDOWN_SECONDS = 2 * 3600


def looks_like_code_exploration(command: str) -> bool:
    """Shell commands that search or dump source code (what the graph answers cheaper).

    Only the first command of each pipeline counts (`pytest | grep FAILED` filters output),
    and heredoc bodies are ignored (a script that merely *contains* "grep" is not a search).
    """
    command = command.split("<<", 1)[0]
    for segment in _SEGMENTS.split(command):
        head = segment.split("|", 1)[0].strip().lstrip("(").strip()
        if not head or head.startswith("cd "):
            continue
        if _SEARCH_CMD.match(head) or _SED_PRINT.match(head) or _DUMP_SOURCE.match(head):
            return True
    return False


# Gemini CLI and Qwen Code send their own tool names to the same hook; without this map the
# guard only ever fired in Claude Code.
_TOOL_ALIASES = {
    "run_shell_command": "Bash",
    "grep_search": "Grep",
    "search_file_content": "Grep",
    "glob": "Glob",
    "read_file": "Read",
}


def handle_pre_tool_use(
    repo_root: Path,
    tool_name: str,
    tool_input: dict[str, Any],
) -> dict[str, Any]:
    """Hook-guard steering broad exploratory searches toward `query_brain` / `inspect_context`."""
    tool_name = _TOOL_ALIASES.get(tool_name, tool_name)
    root = repo_root.resolve()
    state = _load_session_state(root)
    graph_queried = bool(state.get("graph_queried", False))

    exploring = tool_name in ("Glob", "Grep") or (
        tool_name == "Bash" and looks_like_code_exploration(str(tool_input.get("command") or ""))
    )
    mode = load_config(root).guard_mode
    if exploring and not graph_queried and mode != "off":
        # Real use showed advice attached to the tool result is ignored: the agent kept
        # reading 150-line slices with sed. Refusing the *first* exploration of a session,
        # with instructions, makes it switch; after that the shell is never blocked again.
        # At most one refusal per project every 2 hours: editors may re-fire SessionStart
        # (e.g. when the MCP server reconnects), so "once per session" alone repeated it.
        last = float(state.get("guard_denied_at") or 0)
        if mode == "deny_once" and time.time() - last > DENY_COOLDOWN_SECONDS:
            state["guard_denied_at"] = time.time()
            _save_session_state(root, state)
            with CognoiaDB(root, enable_vec=False) as db:
                db.record_telemetry("hook_guard", guard_redirect=1)
            return {"decision": "deny", "reason": GRAPH_FIRST_DENY}
        advised = int(state.get("bash_advised", 0))
        if advised < 2:  # at most twice a session, so shell work is not nagged
            state["bash_advised"] = advised + 1
            _save_session_state(root, state)
            with CognoiaDB(root, enable_vec=False) as db:
                db.record_telemetry("hook_guard", guard_redirect=1)
            return {"decision": "advise", "reason": GRAPH_FIRST_ADVICE}

    if tool_name == "Read":
        has_line_bounds = (
            tool_input.get("offset") is not None
            or tool_input.get("limit") is not None
            or tool_input.get("start_line") is not None
        )
        if has_line_bounds:
            return {"decision": "allow"}

        file_path = str(
            tool_input.get("file_path") or tool_input.get("absolute_path") or tool_input.get("path") or ""
        )
        counts: dict[str, int] = dict(state.get("read_counts", {}))
        prev_reads = counts.get(file_path, 0)
        counts[file_path] = prev_reads + 1
        state["read_counts"] = counts
        _save_session_state(root, state)

        if prev_reads >= 1 and not graph_queried:
            with CognoiaDB(root, enable_vec=False) as db:
                db.record_telemetry("hook_guard", guard_redirect=1)
            return {
                "decision": "advise",
                "reason": (
                    f"Cognoia: repeated full-file Read on `{file_path}` without graph lookup. "
                    "Call `inspect_context` to get exact symbol line ranges and anchored decisions."
                ),
            }

    return {"decision": "allow"}


def _context_output(event_name: str, text: str, notice: str | None = None) -> str:
    """Claude Code only reads `additionalContext` inside `hookSpecificOutput`.

    `notice` goes to `systemMessage`, a short line Claude Code shows to the user.
    """
    out: dict[str, Any] = {
        "hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}
    }
    if notice:
        out["systemMessage"] = notice
    return json.dumps(out, ensure_ascii=False)


def _session_id(payload: dict[str, Any]) -> str | None:
    sid = payload.get("session_id")
    return str(sid) if sid else None


def dispatch_hook_stdin(repo_root: Path, event: str, raw_stdin: str) -> str:
    """Process JSON hook payload from stdin and emit hook-compatible JSON output.

    Never raises (ADR-038): on any error the hook answers `{}` (no context, tool allowed)
    and the traceback goes to `.cognoia/errors.log`.
    """
    try:
        return _dispatch_hook(repo_root, event, raw_stdin)
    except Exception as exc:  # noqa: BLE001 - hooks must never break the agent session
        log_error(repo_root, f"hook:{event}", exc)
        return json.dumps({})


def _dispatch_hook(repo_root: Path, event: str, raw_stdin: str) -> str:
    payload: dict[str, Any] = {}
    raw = raw_stdin.lstrip("\ufeff")  # some shells/editors prepend a UTF-8 BOM
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"prompt": raw}
        payload = parsed if isinstance(parsed, dict) else {}

    if event == "session-start":
        res = handle_session_start(
            repo_root, str(payload.get("source") or "startup"), _session_id(payload)
        )
        return _context_output("SessionStart", res["text"], res["notice"])

    if event == "prompt-submit":
        prompt = str(payload.get("prompt") or payload.get("user_prompt") or "")
        res = handle_prompt_submit(
            repo_root,
            prompt,
            session_id=_session_id(payload),
            transcript_path=str(payload.get("transcript_path") or ""),
        )
        if not res["inject"]:
            return json.dumps({})
        notice = f"🧠 Cognoia: contexto do grafo injetado (~{res['tokens']} tokens)"
        if res.get("nudged"):
            notice += " + lembrete de memória"
        if res.get("warning"):
            notice = res["warning"]
        return _context_output("UserPromptSubmit", res["text"], notice)

    if event == "pre-tool-use":
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        tool_input = payload.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            tool_input = {}
        res = handle_pre_tool_use(repo_root, tool_name, tool_input)
        if res["decision"] == "deny":
            return json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": res["reason"],
                    }
                },
                ensure_ascii=False,
            )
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
