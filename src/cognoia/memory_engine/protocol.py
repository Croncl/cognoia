"""Memory Protocol: canonical memory bodies, session handoffs, topic keys, and curation.

Concepts adapted from Engram (Gentleman-Programming/engram, MIT):

- **Memory Protocol** — every memory body follows `What / Why / Where / Learned`, so
  the agent stores recoverable knowledge instead of loose notes.
- **Session summary** — an end-of-session handoff (`goal / discoveries / completed /
  next_steps / files`) stored under the stable topic `session/<branch>`, so the next
  session (or the agent after context compaction) knows where work stopped.
- **topic_key** — a stable key such as `architecture/auth-model`. The topic *groups*
  memories about one evolving subject; `supersedes_id` *versions* inside the group.
- **suggest / compare / judge** — help the agent reuse existing topics instead of
  fragmenting knowledge, and resolve two overlapping memories explicitly.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from cognoia.storage.db import CognoiaDB, MemoryRecord

PROTOCOL_FIELDS: tuple[str, ...] = ("what", "why", "where", "learned")
# `rejected` is optional: the alternative that was discarded and why. It is the part most
# likely to stop a later session from re-proposing a dead end, so recall always shows it.
PROTOCOL_LABELS = {
    "what": "What",
    "why": "Why",
    "rejected": "Rejected",
    "where": "Where",
    "learned": "Learned",
}

SESSION_FIELDS: tuple[str, ...] = ("goal", "discoveries", "completed", "next_steps", "files")
SESSION_LABELS = {
    "goal": "Goal",
    "discoveries": "Discoveries",
    "completed": "Completed",
    "next_steps": "Next steps",
    "files": "Files",
}

SESSION_KIND = "session_summary"
MEMORY_KINDS = ("decision", "bugfix", "gotcha", "constraint", "notebook_finding", SESSION_KIND)

_KIND_AREA = {
    "decision": "architecture",
    "bugfix": "bugfix",
    "gotcha": "gotcha",
    "constraint": "rule",
    "notebook_finding": "finding",
    SESSION_KIND: "session",
}

_STOPWORDS = {
    # pt
    "para", "com", "sem", "uma", "uns", "das", "dos", "que", "por", "como", "mais", "nao",
    "sobre", "deve", "sempre", "nunca", "antes", "depois", "quando", "isso", "este", "esta",
    "usar", "fazer", "foi", "ser", "tem", "seu", "sua", "nos", "aos", "pelo", "pela",
    # en
    "the", "and", "for", "with", "without", "from", "into", "that", "this", "when", "before",
    "after", "always", "never", "should", "must", "use", "using", "was", "are", "not", "has",
    "what", "why", "where", "learned", "goal", "discoveries", "completed", "next", "steps", "files",
}


# ---------------------------------------------------------------------------
# Body formatting
# ---------------------------------------------------------------------------
def _as_text(value: str | list[str] | None) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        items = [str(v).strip() for v in value if str(v).strip()]
        return "\n".join(f"- {v}" for v in items)
    return str(value).strip()


def _render_sections(labels: dict[str, str], values: dict[str, Any]) -> str:
    parts: list[str] = []
    for key, label in labels.items():
        text = _as_text(values.get(key))
        if not text:
            continue
        sep = "\n" if "\n" in text or text.startswith("- ") else " "
        parts.append(f"**{label}**:{sep}{text}")
    return "\n".join(parts)


def build_protocol_body(
    what: str | None = None,
    why: str | None = None,
    where: str | list[str] | None = None,
    learned: str | None = None,
    rejected: str | None = None,
) -> str:
    """Render a canonical `What / Why / [Rejected] / Where / Learned` memory body."""
    return _render_sections(
        PROTOCOL_LABELS,
        {"what": what, "why": why, "rejected": rejected, "where": where, "learned": learned},
    )


def build_session_body(
    goal: str | None = None,
    discoveries: str | list[str] | None = None,
    completed: str | list[str] | None = None,
    next_steps: str | list[str] | None = None,
    files: str | list[str] | None = None,
) -> str:
    """Render the structured end-of-session handoff body."""
    return _render_sections(
        SESSION_LABELS,
        {
            "goal": goal,
            "discoveries": discoveries,
            "completed": completed,
            "next_steps": next_steps,
            "files": files,
        },
    )


def parse_sections(body: str) -> dict[str, str]:
    """Parse `**Label**: text` sections back into a `{field: text}` dict."""
    label_to_field = {v.lower(): k for k, v in {**PROTOCOL_LABELS, **SESSION_LABELS}.items()}
    out: dict[str, str] = {}
    current: str | None = None
    for line in body.splitlines():
        m = re.match(r"^\s*\*\*([^*]+)\*\*\s*:\s*(.*)$", line)
        if m and m.group(1).strip().lower() in label_to_field:
            current = label_to_field[m.group(1).strip().lower()]
            out[current] = m.group(2).strip()
        elif current is not None:
            out[current] = (out[current] + "\n" + line).strip()
    return out


def _clip(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def memory_summary(body: str, limit: int = 240) -> str:
    """One-line recall summary: the What (or first section, or raw body) + the Rejected option.

    Markdown labels are dropped (they cost characters and say nothing). When the line must
    be cut, the lead is shortened first, down to half the line, so the rejected alternative
    survives the 100-120 character cuts of the prompt hook and `query_brain`.
    """
    sections = {k: " ".join(v.split()) for k, v in parse_sections(body).items() if v.strip()}
    if not sections:
        return _clip(" ".join(body.split()), limit)
    rejected = sections.pop("rejected", "")
    lead = sections.get("what") or sections.get("goal") or next(iter(sections.values()), "")
    if not rejected:
        return _clip(lead, limit)
    tail = f"Rejected: {rejected}"
    if not lead:
        return _clip(tail, limit)
    lead = _clip(lead, max(limit // 2, limit - len(tail) - 3))
    return lead + _clip(f" | {tail}", limit - len(lead))


def protocol_gaps(body: str, kind: str) -> list[str]:
    """Names of protocol sections missing from `body` (empty list = compliant)."""
    required = SESSION_FIELDS[:4] if kind == SESSION_KIND else PROTOCOL_FIELDS
    present = {k for k, v in parse_sections(body).items() if v}
    return [f for f in required if f not in present]


# ---------------------------------------------------------------------------
# Topic keys
# ---------------------------------------------------------------------------
def slugify(text: str, max_words: int = 5) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    words = [w for w in re.split(r"[^a-z0-9]+", norm) if w]
    return "-".join(words[:max_words])


def normalize_topic_key(key: str) -> str:
    """Canonical form: lowercase ASCII slug segments joined by `/` (max 3 segments)."""
    segments = [slugify(seg, max_words=6) for seg in re.split(r"[/:]+", key)]
    return "/".join(s for s in segments if s)[:120]


def _tokens(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    out: set[str] = set()
    for w in re.split(r"[^a-z0-9]+", norm):
        if len(w) < 3 or w in _STOPWORDS:
            continue
        out.add(w)
        if "_" not in w and len(w) > 5 and w.endswith("s"):
            out.add(w[:-1])  # naive plural folding: tokens/token
    return out


def _symbol_tokens(targets: list[str] | None) -> set[str]:
    out: set[str] = set()
    for t in targets or []:
        tail = t.split("::")[-1] if "::" in t else t.rsplit("/", 1)[-1]
        out |= _tokens(tail.replace(".", " ").replace("_", " "))
    return out


def _target_area(targets: list[str] | None) -> str | None:
    """Use the innermost package directory of the first anchor as topic area."""
    for t in targets or []:
        path = t.split(":", 1)[1] if ":" in t.split("::")[0] else t
        path = path.split("::")[0]
        parts = [p for p in path.split("/")[:-1] if p not in ("src", "lib", "app", ".")]
        if parts:
            return slugify(parts[-1])
    return None


def suggest_topic_key(
    db: CognoiaDB,
    title: str,
    body: str = "",
    *,
    kind: str = "decision",
    targets: list[str] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Suggest a `topic_key`, preferring an existing topic over creating a new one."""
    query = _tokens(f"{title} {body[:400]}") | _symbol_tokens(targets)
    matches: list[dict[str, Any]] = []
    for topic in db.list_topics():
        ttoks = _tokens(topic["topic_key"].replace("/", " ").replace("-", " ")) | _tokens(
            topic["title"] or ""
        )
        if not query or not ttoks:
            continue
        inter = query & ttoks
        score = len(inter) / min(len(query), len(ttoks))
        if score > 0:
            matches.append({**topic, "score": round(score, 3), "shared_terms": sorted(inter)})
    matches.sort(key=lambda m: (-m["score"], -m["live"], m["topic_key"]))
    matches = matches[:limit]

    area = _target_area(targets) or _KIND_AREA.get(kind, "general")
    words = [w for w in re.split(r"[^a-z0-9]+", slugify(title, max_words=12)) if w and w not in _STOPWORDS]
    new_key = normalize_topic_key(f"{area}/{'-'.join(words[:4]) or 'general'}")

    reuse = bool(matches) and matches[0]["score"] >= 0.5
    return {
        "recommended": matches[0]["topic_key"] if reuse else new_key,
        "reuse_existing": reuse,
        "new_key": new_key,
        "matches": matches,
        "hint": (
            "Reuse the recommended existing topic: saving with it supersedes the previous version."
            if reuse
            else "No close topic exists; the new key follows `area/subject` (lowercase, hyphenated)."
        ),
    }


def session_topic_key(branch: str) -> str:
    return normalize_topic_key(f"session/{branch}")


# ---------------------------------------------------------------------------
# Curation: compare & judge
# ---------------------------------------------------------------------------
def _similarity(a: MemoryRecord, b: MemoryRecord) -> float:
    ta, tb = _tokens(f"{a.title} {a.body}"), _tokens(f"{b.title} {b.body}")
    if not ta or not tb:
        return 0.0
    return round(len(ta & tb) / len(ta | tb), 3)


def _brief(m: MemoryRecord) -> dict[str, Any]:
    return {
        "id": m.id,
        "kind": m.kind,
        "title": m.title,
        "body": m.body[:600],
        "status": m.status,
        "version": m.version,
        "topic_key": m.topic_key,
        "created_at": m.created_at,
        "anchors": [link["target_id"] for link in m.links],
    }


def compare_memories(db: CognoiaDB, a_id: str, b_id: str) -> dict[str, Any]:
    """Compare two memories and recommend a verdict for `judge_memories`."""
    a, b = db.get_memory(a_id), db.get_memory(b_id)
    if a is None or b is None:
        return {"error": "memory_not_found", "missing": [i for i, m in ((a_id, a), (b_id, b)) if m is None]}

    shared = sorted({x["target_id"] for x in a.links} & {x["target_id"] for x in b.links})
    same_topic = bool(a.topic_key) and a.topic_key == b.topic_key
    sim = _similarity(a, b)
    newer, older = (a, b) if (a.created_at, a.id) >= (b.created_at, b.id) else (b, a)

    if "superseded" in (a.status, b.status):
        verdict, reason = "already_resolved", "One of them is already superseded."
    elif sim >= 0.55 or (same_topic and sim >= 0.2):
        verdict = "supersedes"
        reason = "Same subject with heavy overlap; keep the newer one as the current version."
    elif same_topic or shared or sim >= 0.25:
        verdict = "related"
        reason = "Different facts about the same subject; keep both under one topic_key."
    else:
        verdict, reason = "unrelated", "Low overlap and no shared anchors."

    return {
        "a": _brief(a),
        "b": _brief(b),
        "similarity": sim,
        "same_topic": same_topic,
        "shared_anchors": shared,
        "recommendation": {
            "verdict": verdict,
            "winner_id": newer.id,
            "loser_id": older.id,
            "reason": reason,
        },
    }


JUDGE_VERDICTS = ("supersedes", "duplicate", "related", "unrelated")


def judge_memories(
    db: CognoiaDB,
    winner_id: str,
    loser_id: str,
    verdict: str,
    *,
    topic_key: str | None = None,
) -> dict[str, Any]:
    """Apply a curation verdict between two memories.

    - `supersedes` / `duplicate`: `loser` becomes `superseded`; `winner` inherits its version
      chain (when it has none) and its topic_key (when it has none).
    - `related`: both are kept and grouped under one topic_key.
    - `unrelated`: nothing changes.
    """
    if verdict not in JUDGE_VERDICTS:
        return {"error": f"verdict must be one of {JUDGE_VERDICTS}"}
    if winner_id == loser_id:
        return {"error": "winner_id and loser_id must differ"}
    winner, loser = db.get_memory(winner_id), db.get_memory(loser_id)
    if winner is None or loser is None:
        return {"error": "memory_not_found"}

    changes: list[str] = []
    if verdict in ("supersedes", "duplicate"):
        db.update_memory_status(loser.id, "superseded")
        changes.append(f"{loser.id} -> superseded")
        fields: dict[str, Any] = {}
        if not winner.supersedes_id:
            fields["supersedes_id"] = loser.id
            fields["version"] = max(winner.version, loser.version + 1)
        key = topic_key or winner.topic_key or loser.topic_key
        if key and key != winner.topic_key:
            fields["topic_key"] = normalize_topic_key(key)
        if fields:
            db.set_memory_fields(winner.id, **fields)
            changes.append(f"{winner.id} <- {sorted(fields)}")
    elif verdict == "related":
        key = normalize_topic_key(
            topic_key
            or winner.topic_key
            or loser.topic_key
            or suggest_topic_key(db, winner.title, winner.body, kind=winner.kind)["new_key"]
        )
        for m in (winner, loser):
            if m.topic_key != key:
                db.set_memory_fields(m.id, topic_key=key)
                changes.append(f"{m.id} topic_key={key}")

    return {
        "verdict": verdict,
        "changes": changes,
        "winner": _brief(db.get_memory(winner.id)),  # type: ignore[arg-type]
        "loser": _brief(db.get_memory(loser.id)),  # type: ignore[arg-type]
    }
