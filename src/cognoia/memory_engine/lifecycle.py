"""Versioned episodic memory lifecycle: store, supersede, revalidate, archive, history."""

from __future__ import annotations

from cognoia.fault import log_error
from cognoia.memory_engine.embeddings import EmbedderProtocol
from cognoia.memory_engine.protocol import (
    SESSION_KIND,
    build_session_body,
    normalize_topic_key,
    session_topic_key,
)
from cognoia.memory_engine.safety import ensure_no_secrets, trust_new_memory
from cognoia.storage.db import CognoiaDB, MemoryRecord, utc_now_iso


def store_memory(
    db: CognoiaDB,
    *,
    kind: str,
    title: str,
    body: str,
    branch: str,
    commit_sha: str | None = None,
    scope: str = "symbol",
    targets: list[dict[str, str]] | None = None,
    supersedes_id: str | None = None,
    embedder: EmbedderProtocol | None = None,
    topic_key: str | None = None,
) -> str:
    """Persist a memory and optionally index its dense embedding.

    A `topic_key` is normalized and, when a live memory already owns it, the new memory
    supersedes that one (see `CognoiaDB.create_memory`).
    """
    ensure_no_secrets(title, body)
    if topic_key:
        topic_key = normalize_topic_key(topic_key) or None
    mem_id = db.create_memory(
        kind=kind,
        title=title,
        body=body,
        branch=branch,
        commit_sha=commit_sha,
        scope=scope,
        targets=targets,
        supersedes_id=supersedes_id,
        topic_key=topic_key,
    )
    if embedder is not None and db.vec_loaded:
        try:
            vecs = embedder.encode_memories([f"{title}\n{body}"])
        except Exception as exc:  # noqa: BLE001 - memory is kept; FTS still finds it (ADR-038)
            log_error(getattr(db, "repo_root", None), "embedder:encode_memories", exc)
            vecs = []
        if vecs:
            db.upsert_memory_dense(mem_id, vecs[0])
    trust_new_memory(db, mem_id)
    return mem_id


def supersede_memory(
    db: CognoiaDB,
    memory_id: str,
    *,
    reason: str | None = None,
    new_title: str | None = None,
    new_body: str | None = None,
    branch: str | None = None,
    commit_sha: str | None = None,
    embedder: EmbedderProtocol | None = None,
) -> str | None:
    """Retire `memory_id`, optionally creating a successor version preserving links."""
    existing = db.get_memory(memory_id)
    if existing is None:
        return None

    if new_title and new_body:
        return store_memory(
            db,
            kind=existing.kind,
            title=new_title,
            body=new_body,
            branch=branch or existing.branch,
            commit_sha=commit_sha or existing.commit_sha,
            scope=existing.scope,
            targets=existing.links,
            supersedes_id=memory_id,
            embedder=embedder,
            topic_key=existing.topic_key,
        )

    db.update_memory_status(memory_id, "superseded")
    if reason:
        # Append an audit note by storing a short superseded replacement only if requested;
        # otherwise keep status='superseded' cleanly.
        return memory_id
    return memory_id


def revalidate_memory(db: CognoiaDB, memory_id: str) -> MemoryRecord | None:
    """Confirm a `stale` or `needs_review` memory is still valid."""
    existing = db.get_memory(memory_id)
    if existing is None:
        return None
    db.update_memory_status(memory_id, "active", revalidated_at=utc_now_iso())
    return db.get_memory(memory_id)


def archive_memory(db: CognoiaDB, memory_id: str) -> None:
    """Archive a memory by marking it `superseded` without deleting history."""
    db.update_memory_status(memory_id, "superseded")


def get_history(db: CognoiaDB, memory_id: str) -> list[MemoryRecord]:
    """Return full chronological version history for a memory."""
    return db.get_memory_history(memory_id)


def store_session_summary(
    db: CognoiaDB,
    *,
    branch: str,
    goal: str,
    discoveries: str | list[str] | None = None,
    completed: str | list[str] | None = None,
    next_steps: str | list[str] | None = None,
    files: list[str] | None = None,
    commit_sha: str | None = None,
    embedder: EmbedderProtocol | None = None,
) -> str:
    """Store the end-of-session handoff under `session/<branch>`.

    The stable topic means each new summary supersedes the previous one for that branch:
    the latest handoff is always the live one, older ones remain as history.
    """
    body = build_session_body(goal, discoveries, completed, next_steps, files)
    targets = [{"target_id": f, "target_kind": "file", "relation": "OBSERVED_IN"} for f in files or []]
    title = f"Session handoff: {goal.strip().splitlines()[0][:80]}"
    return store_memory(
        db,
        kind=SESSION_KIND,
        title=title,
        body=body,
        branch=branch,
        commit_sha=commit_sha,
        scope="global",
        targets=targets,
        embedder=embedder,
        topic_key=session_topic_key(branch),
    )


def latest_session_summary(db: CognoiaDB, branch: str) -> MemoryRecord | None:
    """Live session handoff for `branch`, if any."""
    return db.get_topic_head(session_topic_key(branch))
