"""Versioned episodic memory lifecycle: store, supersede, revalidate, archive, history."""

from __future__ import annotations

from syngraph.memory_engine.embeddings import EmbedderProtocol
from syngraph.storage.db import MemoryRecord, SynGraphDB, utc_now_iso


def store_memory(
    db: SynGraphDB,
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
) -> str:
    """Persist a memory and optionally index its dense embedding."""
    mem_id = db.create_memory(
        kind=kind,
        title=title,
        body=body,
        branch=branch,
        commit_sha=commit_sha,
        scope=scope,
        targets=targets,
        supersedes_id=supersedes_id,
    )
    if embedder is not None and db.vec_loaded:
        vecs = embedder.encode_memories([f"{title}\n{body}"])
        if vecs:
            db.upsert_memory_dense(mem_id, vecs[0])
    return mem_id


def supersede_memory(
    db: SynGraphDB,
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
        )

    db.update_memory_status(memory_id, "superseded")
    if reason:
        # Append an audit note by storing a short superseded replacement only if requested;
        # otherwise keep status='superseded' cleanly.
        return memory_id
    return memory_id


def revalidate_memory(db: SynGraphDB, memory_id: str) -> MemoryRecord | None:
    """Confirm a `stale` or `needs_review` memory is still valid."""
    existing = db.get_memory(memory_id)
    if existing is None:
        return None
    db.update_memory_status(memory_id, "active", revalidated_at=utc_now_iso())
    return db.get_memory(memory_id)


def archive_memory(db: SynGraphDB, memory_id: str) -> None:
    """Archive a memory by marking it `superseded` without deleting history."""
    db.update_memory_status(memory_id, "superseded")


def get_history(db: SynGraphDB, memory_id: str) -> list[MemoryRecord]:
    """Return full chronological version history for a memory."""
    return db.get_memory_history(memory_id)
