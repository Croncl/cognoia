"""Team sync of `memory.db` through Git: readable JSONL or append-only compressed chunks.

- **JSONL** (`.cognoia/memories.jsonl`): one file rewritten on export — easy to review in
  a PR, good for small teams.
- **Chunks** (`.cognoia/chunks/*.jsonl.gz`): each export appends one new gzip chunk with
  only the records that changed since the existing chunks. Old chunks are never rewritten,
  so history stays small and diffs never explode when many memories change at once.

Both formats import idempotently: new ids are inserted, known ids get their mutable fields
(`status`, `revalidated_at`, `topic_key`) updated when they differ.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cognoia.memory_engine.safety import find_secrets
from cognoia.storage.db import CognoiaDB

_MUTABLE_FIELDS = ("status", "revalidated_at", "topic_key")


def _record_json(rec: dict[str, Any]) -> str:
    return json.dumps(rec, ensure_ascii=False, sort_keys=True)


def _as_record(mem: Any) -> dict[str, Any]:
    """Exported form of a memory. `author` only when known, so memories saved before it
    existed keep the same bytes and fingerprint (no rewrite of every chunk)."""
    rec = asdict(mem)
    if rec.get("author") is None:
        rec.pop("author", None)
    return rec


def _fingerprint(rec: dict[str, Any]) -> str:
    return hashlib.sha256(_record_json(rec).encode("utf-8")).hexdigest()


def _apply_record(db: CognoiaDB, rec: dict[str, Any]) -> str:
    """Insert or update one exported memory record. Returns `imported|updated|skipped`."""
    existing = db.get_memory(rec["id"])
    if existing is None:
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
            topic_key=rec.get("topic_key"),
            author=rec.get("author"),
        )
        if rec.get("revalidated_at"):
            db.update_memory_status(
                rec["id"], rec.get("status", "active"), revalidated_at=rec["revalidated_at"]
            )
        return "imported"

    changed = False
    if (rec.get("status") and rec["status"] != existing.status) or (
        rec.get("revalidated_at") and rec["revalidated_at"] != existing.revalidated_at
    ):
        db.update_memory_status(
            rec["id"], rec.get("status", existing.status), revalidated_at=rec.get("revalidated_at")
        )
        changed = True
    if rec.get("topic_key") and rec["topic_key"] != existing.topic_key:
        db.set_memory_fields(rec["id"], topic_key=rec["topic_key"])
        changed = True
    return "updated" if changed else "skipped"


def _import_records(db: CognoiaDB, records: list[dict[str, Any]]) -> dict[str, int]:
    # ULID order guarantees `supersedes_id` parents are inserted before children.
    records.sort(key=lambda r: r["id"])
    counts = {"imported": 0, "updated": 0, "skipped": 0, "blocked": 0}
    for rec in records:
        # Imported memories come from outside: never let a secret in. They also stay
        # unverified (not added to the local trust store) until a person approves them.
        if find_secrets(rec.get("title"), rec.get("body")):
            counts["blocked"] += 1
            continue
        counts[_apply_record(db, rec)] += 1
    return counts


# ---------------------------------------------------------------------------
# JSONL
# ---------------------------------------------------------------------------
def export_memories(db: CognoiaDB, output_path: Path) -> int:
    """Export all memories in deterministic ULID order to `.cognoia/memories.jsonl`."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    memories = db.list_memories()
    with output_path.open("w", encoding="utf-8") as f:
        for mem in memories:
            f.write(_record_json(_as_record(mem)) + "\n")
    return len(memories)


def import_memories(db: CognoiaDB, input_path: Path) -> tuple[int, int]:
    """Import memories from `.cognoia/memories.jsonl` idempotently.

    Returns:
        Tuple `(imported_or_updated_count, skipped_count)`.
    """
    if not input_path.exists():
        return (0, 0)
    records = [
        json.loads(line) for line in input_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    counts = _import_records(db, records)
    return (counts["imported"] + counts["updated"], counts["skipped"] + counts["blocked"])


# ---------------------------------------------------------------------------
# Compressed chunks
# ---------------------------------------------------------------------------
def _read_chunk(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _chunk_files(chunks_dir: Path) -> list[Path]:
    return sorted(chunks_dir.glob("*.jsonl.gz")) if chunks_dir.is_dir() else []


def export_chunks(db: CognoiaDB, chunks_dir: Path) -> dict[str, Any]:
    """Append one gzip chunk with memories new or changed since the existing chunks."""
    chunks_dir.mkdir(parents=True, exist_ok=True)
    latest: dict[str, str] = {}
    for chunk in _chunk_files(chunks_dir):
        for rec in _read_chunk(chunk):
            latest[rec["id"]] = _fingerprint(rec)

    delta = [
        rec
        for rec in (_as_record(m) for m in db.list_memories())
        if latest.get(rec["id"]) != _fingerprint(rec)
    ]
    if not delta:
        return {"written": None, "records": 0, "chunks": len(_chunk_files(chunks_dir))}

    payload = "".join(_record_json(r) + "\n" for r in delta).encode("utf-8")
    buf = io.BytesIO()
    # mtime=0 -> byte-identical output for identical content (stable in Git).
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        gz.write(payload)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    out = chunks_dir / f"{stamp}-{hashlib.sha256(payload).hexdigest()[:10]}.jsonl.gz"
    out.write_bytes(buf.getvalue())
    return {"written": out, "records": len(delta), "chunks": len(_chunk_files(chunks_dir))}


def import_chunks(db: CognoiaDB, chunks_dir: Path) -> dict[str, int]:
    """Replay all chunks in name (time) order; the last version of each record wins."""
    merged: dict[str, dict[str, Any]] = {}
    for chunk in _chunk_files(chunks_dir):
        for rec in _read_chunk(chunk):
            merged[rec["id"]] = rec
    return _import_records(db, list(merged.values()))
