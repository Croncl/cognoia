"""Two-level AST-anchored staleness detection (`stale` vs `needs_review`)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from cognoia.memory_engine.citations import flag_changed_body
from cognoia.storage.db import CodeNodeInput, CognoiaDB


@dataclass
class StalenessReport:
    stale_memory_ids: list[str] = field(default_factory=list)
    needs_review_memory_ids: list[str] = field(default_factory=list)
    removed: dict[str, sqlite3.Row] = field(default_factory=dict)  # nodes no longer in the file


def evaluate_file_staleness(
    db: CognoiaDB,
    file_id: int,
    new_nodes: list[CodeNodeInput],
) -> StalenessReport:
    """Compare previous AST hashes against `new_nodes` and flag anchored memories.

    Rules:
    - `signature_hash` changed -> anchored memories become `stale`.
    - symbol gone from the file -> only listed in `removed`: it may have moved (ADR-089).
    - `signature_hash` unchanged, `body_hash` changed -> anchored memories become `needs_review`,
      unless they cite lines that are still there (ADR-095).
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
            report.removed[node_id] = old_row
            continue

        if old_row["signature_hash"] != new_node.signature_hash:
            report.stale_memory_ids.extend(db.mark_memories_for_node(node_id, "stale"))
        elif old_row["body_hash"] != new_node.body_hash:
            report.needs_review_memory_ids.extend(
                flag_changed_body(db, node_id, new_node.start_line, new_node.end_line)
            )

    return report
