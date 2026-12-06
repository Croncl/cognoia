"""Two-level AST-anchored staleness detection (`stale` vs `needs_review`)."""

from __future__ import annotations

from dataclasses import dataclass, field

from syngraph.storage.db import CodeNodeInput, SynGraphDB


@dataclass
class StalenessReport:
    stale_memory_ids: list[str] = field(default_factory=list)
    needs_review_memory_ids: list[str] = field(default_factory=list)


def evaluate_file_staleness(
    db: SynGraphDB,
    file_id: int,
    new_nodes: list[CodeNodeInput],
) -> StalenessReport:
    """Compare previous AST hashes against `new_nodes` and flag anchored memories.

    Rules:
    - `signature_hash` changed or symbol removed -> anchored memories become `stale`.
    - `signature_hash` unchanged, `body_hash` changed -> anchored memories become `needs_review`.
    - `scope = 'global'` memories are never automatically invalidated.
    """
    report = StalenessReport()
    old_nodes = db.get_nodes_for_file(file_id)
    if not old_nodes:
        return report

    new_by_id = {n.id: n for n in new_nodes}

    for node_id, old_row in old_nodes.items():
        new_node = new_by_id.get(node_id)
        if new_node is None:
            report.stale_memory_ids.extend(db.mark_memories_for_node(node_id, "stale"))
            continue

        if old_row["signature_hash"] != new_node.signature_hash:
            report.stale_memory_ids.extend(db.mark_memories_for_node(node_id, "stale"))
        elif old_row["body_hash"] != new_node.body_hash:
            report.needs_review_memory_ids.extend(db.mark_memories_for_node(node_id, "needs_review"))

    return report


def mark_deleted_nodes_stale(db: SynGraphDB, deleted_node_ids: list[str]) -> list[str]:
    """Mark memories anchored to deleted nodes as `stale`."""
    stale_ids: list[str] = []
    for node_id in deleted_node_ids:
        stale_ids.extend(db.mark_memories_for_node(node_id, "stale"))
    return stale_ids
