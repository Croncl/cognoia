"""Memories, their anchors, topics, versions and usage events in `memory.db`.

A mixin of `CognoiaDB`: use it through `CognoiaDB`, never alone.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable
from typing import Any

from ulid import ULID

from cognoia.storage.base import StoreBase
from cognoia.storage.records import MemoryRecord, utc_now_iso


class MemoryStore(StoreBase):
    def create_memory(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        branch: str,
        commit_sha: str | None = None,
        scope: str = "symbol",
        targets: list[dict[str, str]] | None = None,
        supersedes_id: str | None = None,
        memory_id: str | None = None,
        status: str = "active",
        version: int | None = None,
        created_at: str | None = None,
        topic_key: str | None = None,
        author: str | None = None,
    ) -> str:
        """Insert a versioned episodic memory and anchor links.

        When `topic_key` is given without an explicit `supersedes_id`, the newest live
        memory of that topic is superseded automatically: the topic groups, the
        `supersedes_id` chain versions inside the group. The other way round, a new version
        given only `supersedes_id` keeps the topic of the one it replaces (ADR-094).
        """
        mem_id = memory_id or str(ULID())
        ts = created_at or utc_now_iso()
        ver = version if version is not None else 1
        if topic_key and not supersedes_id and status != "superseded" and memory_id is None:
            current = self.get_topic_head(topic_key)
            if current is not None:
                supersedes_id = current.id

        if supersedes_id:
            prev = self.mem_conn.execute(
                "SELECT version, topic_key FROM memories WHERE id = ?",
                (supersedes_id,),
            ).fetchone()
            if prev is not None:
                if version is None:
                    ver = int(prev["version"]) + 1
                self.mem_conn.execute(
                    "UPDATE memories SET status = 'superseded' WHERE id = ?",
                    (supersedes_id,),
                )
                self.fts_delete("memory", [supersedes_id])
                # Not on import (`memory_id` given: the record says its own topic), and not when
                # the topic already has another live version.
                old_topic = prev["topic_key"]
                if not topic_key and memory_id is None and old_topic and self.get_topic_head(old_topic) is None:
                    topic_key = old_topic

        self.mem_conn.execute(
            """
            INSERT INTO memories(
                id, kind, scope, title, body, status, version,
                supersedes_id, branch, commit_sha, created_at, revalidated_at, topic_key, author
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                mem_id, kind, scope, title, body, status, ver,
                supersedes_id, branch, commit_sha, ts, topic_key, author,
            ),
        )

        for link in targets or []:
            self.mem_conn.execute(
                """
                INSERT OR IGNORE INTO memory_links(memory_id, target_id, target_kind, relation, cite)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    mem_id,
                    link["target_id"],
                    link.get("target_kind", "node"),
                    link.get("relation", "ABOUT"),
                    link.get("cite"),
                ),
            )

        self.mem_conn.commit()

        if status != "superseded":
            self.fts_delete("memory", [mem_id])
            self.fts_insert("memory", mem_id, title, body)
            self.struct_conn.commit()
        return mem_id

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        row = self.mem_conn.execute(
            "SELECT * FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if row is None:
            return None
        links = self._get_links_for_memory(memory_id)
        return self._row_to_memory(row, links)

    def _get_links_for_memory(self, memory_id: str) -> list[dict[str, str]]:
        rows = self.mem_conn.execute(
            "SELECT target_id, target_kind, relation, cite FROM memory_links WHERE memory_id = ?"
            " ORDER BY target_id, relation",
            (memory_id,),
        ).fetchall()
        return [
            {
                "target_id": r["target_id"],
                "target_kind": r["target_kind"],
                "relation": r["relation"],
                # only when set, so exported memories without it keep the same bytes
                **({"cite": r["cite"]} if r["cite"] else {}),
            }
            for r in rows
        ]

    @staticmethod
    def _row_to_memory(row: sqlite3.Row, links: list[dict[str, str]]) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            kind=row["kind"],
            scope=row["scope"],
            title=row["title"],
            body=row["body"],
            status=row["status"],
            version=int(row["version"]),
            supersedes_id=row["supersedes_id"],
            branch=row["branch"],
            commit_sha=row["commit_sha"],
            created_at=row["created_at"],
            revalidated_at=row["revalidated_at"],
            links=links,
            topic_key=row["topic_key"] if "topic_key" in row.keys() else None,  # noqa: SIM118 (sqlite3.Row)
            author=row["author"] if "author" in row.keys() else None,  # noqa: SIM118 (sqlite3.Row)
        )

    def get_topic_head(self, topic_key: str) -> MemoryRecord | None:
        """Newest non-superseded memory for `topic_key`."""
        row = self.mem_conn.execute(
            """
            SELECT * FROM memories
            WHERE topic_key = ? AND status != 'superseded'
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (topic_key,),
        ).fetchone()
        return self._row_to_memory(row, self._get_links_for_memory(row["id"])) if row else None

    def list_topics(self) -> list[dict[str, Any]]:
        """Distinct topic keys with live/total counts and the newest title."""
        rows = self.mem_conn.execute(
            """
            SELECT topic_key,
                   COUNT(*) AS total,
                   SUM(status != 'superseded') AS live,
                   MAX(created_at) AS last_at
            FROM memories WHERE topic_key IS NOT NULL
            GROUP BY topic_key ORDER BY topic_key
            """
        ).fetchall()
        out = []
        for r in rows:
            head = self.get_topic_head(r["topic_key"])
            out.append(
                {
                    "topic_key": r["topic_key"],
                    "total": int(r["total"]),
                    "live": int(r["live"] or 0),
                    "last_at": r["last_at"],
                    "title": head.title if head else None,
                }
            )
        return out

    def list_memories(
        self,
        *,
        statuses: list[str] | None = None,
        branch: str | None = None,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        if branch:
            clauses.append("branch = ?")
            params.append(branch)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.mem_conn.execute(
            f"SELECT * FROM memories {where} ORDER BY id ASC",
            params,
        ).fetchall()
        return [self._row_to_memory(r, self._get_links_for_memory(r["id"])) for r in rows]

    def get_memories_for_target(
        self,
        target_id: str,
        statuses: list[str] | None = None,
    ) -> list[sqlite3.Row]:
        """Cross-database query using ATTACH (`mem.memories` joined with `code_nodes`)."""
        self.ensure_attached()
        statuses = statuses or ["active", "stale", "needs_review"]
        placeholders = ",".join("?" for _ in statuses)
        return self.struct_conn.execute(
            f"""
            SELECT m.*, ml.relation, ml.target_kind, cn.name AS symbol_name, cn.signature
            FROM mem.memories m
            JOIN mem.memory_links ml ON ml.memory_id = m.id
            LEFT JOIN code_nodes cn ON cn.id = ml.target_id
            WHERE ml.target_id = ?
              AND m.status IN ({placeholders})
            ORDER BY m.created_at DESC
            """,
            [target_id, *statuses],
        ).fetchall()

    def update_memory_status(
        self,
        memory_id: str,
        status: str,
        revalidated_at: str | None = None,
    ) -> None:
        self.mem_conn.execute(
            """
            UPDATE memories
            SET status = ?, revalidated_at = COALESCE(?, revalidated_at)
            WHERE id = ?
            """,
            (status, revalidated_at, memory_id),
        )
        self.mem_conn.commit()
        if status == "superseded":
            self.fts_delete("memory", [memory_id])
            self.struct_conn.commit()

    def set_memory_fields(self, memory_id: str, **fields: Any) -> None:
        """Update curation fields (`topic_key`, `supersedes_id`, `version`) of one memory."""
        allowed = {"topic_key", "supersedes_id", "version"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unsupported memory fields: {sorted(bad)}")
        if not fields:
            return
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self.mem_conn.execute(
            f"UPDATE memories SET {assignments} WHERE id = ?",
            [*fields.values(), memory_id],
        )
        self.mem_conn.commit()

    def replace_memory_text(self, memory_id: str, title: str, body: str) -> None:
        """Rewrite a memory's text in place (used only to redact leaked secrets)."""
        self.mem_conn.execute(
            "UPDATE memories SET title = ?, body = ? WHERE id = ?", (title, body, memory_id)
        )
        self.mem_conn.commit()
        if self.fts_update("memory", memory_id, title, body):
            self.struct_conn.commit()

    def anchored_targets(self, targets: Iterable[str], branch: str) -> set[str]:
        """Those of `targets` (node ids or file paths) that a live memory is anchored to.

        File paths carry no branch, so a path counts only for memories saved on `branch`."""
        rows = self.mem_conn.execute(
            """
            SELECT DISTINCT ml.target_id
            FROM memory_links ml JOIN memories m ON m.id = ml.memory_id
            WHERE ml.target_id IN (SELECT value FROM json_each(?))
              AND m.status != 'superseded' AND m.kind != 'session_summary'
              AND (instr(ml.target_id, '::') > 0 OR m.branch = ?)
            """,
            (json.dumps(list(targets)), branch),
        ).fetchall()
        return {r["target_id"] for r in rows}

    def move_anchor(self, old: str, new: str, *, branch: str | None = None) -> list[str]:
        """Point the live memories anchored to `old` at `new`; returns their ids. With `branch`,
        only memories saved on it (for file paths, which carry no branch)."""
        rows = self.mem_conn.execute(
            """
            SELECT DISTINCT m.id FROM memories m JOIN memory_links ml ON ml.memory_id = m.id
            WHERE ml.target_id = ? AND m.status != 'superseded' AND m.kind != 'session_summary'
              AND (? IS NULL OR m.branch = ?)
            """,
            (old, branch, branch),
        ).fetchall()
        ids = [r["id"] for r in rows]
        for mem_id in ids:
            # OR IGNORE: the memory may already be anchored to the new place; drop the old link then
            self.mem_conn.execute(
                "UPDATE OR IGNORE memory_links SET target_id = ? WHERE memory_id = ? AND target_id = ?",
                (new, mem_id, old),
            )
            self.mem_conn.execute(
                "DELETE FROM memory_links WHERE memory_id = ? AND target_id = ?", (mem_id, old)
            )
        if ids:
            self.mem_conn.commit()
        return ids

    def cites_on(self, node_id: str) -> dict[str, str | None]:
        """Memory id -> the lines it cites in `node_id`; None when it is about the whole symbol."""
        out: dict[str, str | None] = {}
        for r in self.mem_conn.execute(
            "SELECT memory_id, cite FROM memory_links WHERE target_id = ?", (node_id,)
        ):
            before = out.get(r["memory_id"], "")
            out[r["memory_id"]] = None if before is None or not r["cite"] else f"{before} {r['cite']}".strip()
        return out

    def mark_memories_for_node(
        self, node_id: str, new_status: str, *, branch: str | None = None, keep: Collection[str] = ()
    ) -> list[str]:
        """Update non-global active/needs_review memories anchored to `node_id` (or to a file
        path; pass `branch` then, since a path does not say which branch lost the file).
        Those in `keep` are left as they are."""
        if new_status not in {"stale", "needs_review"}:
            raise ValueError(f"Invalid staleness status: {new_status}")

        eligible_from = ("active", "needs_review") if new_status == "stale" else ("active",)
        placeholders = ",".join("?" for _ in eligible_from)
        rows = self.mem_conn.execute(
            f"""
            SELECT DISTINCT m.id
            FROM memories m
            JOIN memory_links ml ON ml.memory_id = m.id
            WHERE ml.target_id = ?
              AND m.scope != 'global'
              AND (? IS NULL OR m.branch = ?)
              AND m.status IN ({placeholders})
            """,
            [node_id, branch, branch, *eligible_from],
        ).fetchall()

        affected = [r["id"] for r in rows if r["id"] not in keep]
        if affected:
            id_placeholders = ",".join("?" for _ in affected)
            self.mem_conn.execute(
                f"UPDATE memories SET status = ? WHERE id IN ({id_placeholders})",
                [new_status, *affected],
            )
            self.mem_conn.commit()
        return affected

    def get_memory_history(self, memory_id: str) -> list[MemoryRecord]:
        """Return the full chronological version chain containing `memory_id`."""
        current = self.get_memory(memory_id)
        if current is None:
            return []

        root = current
        visited_back: set[str] = {root.id}
        while root.supersedes_id and root.supersedes_id not in visited_back:
            parent = self.get_memory(root.supersedes_id)
            if parent is None:
                break
            visited_back.add(parent.id)
            root = parent

        chain: list[MemoryRecord] = [root]
        visited_fwd: set[str] = {root.id}
        cur_id = root.id
        while True:
            child_row = self.mem_conn.execute(
                "SELECT id FROM memories WHERE supersedes_id = ? ORDER BY version ASC LIMIT 1",
                (cur_id,),
            ).fetchone()
            if child_row is None or child_row["id"] in visited_fwd:
                break
            child = self.get_memory(child_row["id"])
            if child is None:
                break
            visited_fwd.add(child.id)
            chain.append(child)
            cur_id = child.id
        return chain

    # ------------------------------------------------------------------
    # Local token telemetry & estimated savings
    # ------------------------------------------------------------------

    def record_memory_events(self, memory_ids: Any, event: str, source: str) -> None:
        """Log that memories were surfaced to the agent or explicitly judged (local only)."""
        ids = [m for m in dict.fromkeys(memory_ids) if m]
        if not ids:
            return
        now = utc_now_iso()
        self.struct_conn.executemany(
            "INSERT INTO memory_events(memory_id, event, source, created_at) VALUES (?, ?, ?, ?)",
            [(mid, event, source, now) for mid in ids],
        )
        self.struct_conn.commit()

    def memory_usage(self) -> dict[str, dict[str, Any]]:
        """Per memory: times surfaced, last surfaced, and counts of explicit feedback events."""
        usage: dict[str, dict[str, Any]] = {}
        for r in self.struct_conn.execute(
            """
            SELECT memory_id, event, COUNT(*) AS n, MAX(created_at) AS last_at
            FROM memory_events GROUP BY memory_id, event
            """
        ):
            u = usage.setdefault(r["memory_id"], {"surfaced": 0, "last_surfaced": None, "feedback": {}})
            if r["event"] == "surfaced":
                u["surfaced"], u["last_surfaced"] = r["n"], r["last_at"]
            else:
                u["feedback"][r["event"]] = r["n"]
        return usage
