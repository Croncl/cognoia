"""Incremental JSONL export and import for team-shared `memory.db`."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from syngraph.storage.db import SynGraphDB


def export_memories(db: SynGraphDB, output_path: Path) -> int:
    """Export all memories in deterministic ULID order to `.syngraph/memories.jsonl`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    memories = db.list_memories()
    with output_path.open("w", encoding="utf-8") as f:
        for mem in memories:
            payload = asdict(mem)
            f.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return len(memories)


def import_memories(db: SynGraphDB, input_path: Path) -> tuple[int, int]:
    """Import memories from `.syngraph/memories.jsonl` idempotently.

    Returns:
        Tuple `(imported_count, skipped_count)`.
    """
    if not input_path.exists():
        return (0, 0)

    imported = 0
    skipped = 0
    records: list[dict] = []
    with input_path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue
            records.append(json.loads(stripped))

    # Sort by ULID id to ensure `supersedes_id` parents are inserted before children.
    records.sort(key=lambda r: r["id"])

    for rec in records:
        existing = db.get_memory(rec["id"])
        if existing is not None:
            skipped += 1
            continue

        db.create_memory(
            memory_id=rec["id"],
            kind=rec["kind"],
            scope=rec.get("scope", "symbol"),
            title=rec["title"],
            body=rec["body"],
            status=rec.get("status", "active"),
            version=int(rec.get("version", 1)),
            supersedes_id=rec.get("supersedes_id"),
            branch=rec["branch"],
            commit_sha=rec.get("commit_sha"),
            created_at=rec.get("created_at"),
            targets=rec.get("links", []),
        )
        if rec.get("revalidated_at"):
            db.update_memory_status(
                rec["id"],
                rec.get("status", "active"),
                revalidated_at=rec["revalidated_at"],
            )
        imported += 1

    return (imported, skipped)
