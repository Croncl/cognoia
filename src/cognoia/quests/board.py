"""Questboard: missions posted by a lead agent (or a person) and taken by the others (ADR-073).

The board is coordination, not knowledge: it lives in its own `quests.db`, next to the shared
`memory.db` of the main worktree (ADR-072), so every worktree and every agent on this machine
sees the same board. It is never committed (local, changes every minute).

Lifecycle::

    open --claim--> claimed --submit--> review --approve--> done
      ^               |  ^                 |
      |  release /    |  +----reject-------+   (attempts + 1; at max_attempts -> blocked)
      +-- lease ends -+
    any live state --block--> blocked --reopen--> open;   --cancel--> cancelled

Rules enforced here, the same for every agent:
- a claim is one UPDATE guarded by the current status, so two agents never hold one quest;
- only the holder submits; nobody approves or rejects their own work;
- a quest with a reviewer is decided only by that reviewer, the lead (`quest_lead`) or a person.
  Without one of its own, what a headless runner did waits for the lead, or for the runner's
  `reviewed_by` when `quest_cross_review` is on (ADR-098, ADR-099);
- a claim has a lease (default 2 h): a forgotten one goes back to the board by itself;
- `to` names who may take the quest: an agent (`qwen-1`), a role (`executor`) or `local`
  (the headless runner); empty means anyone.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

from cognoia.config import load_config, shared_data_dir
from cognoia.memory_engine.safety import ensure_no_secrets

QUESTS_FILE = "quests.db"
STATUSES = ("open", "claimed", "review", "done", "blocked", "cancelled")
LIVE = ("open", "claimed", "review", "blocked")
DEFAULT_LEASE_H = 2.0
MAX_ATTEMPTS = 3
HUMAN = "human"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS quests (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL DEFAULT '',
    accept       TEXT NOT NULL DEFAULT '',   -- acceptance criteria
    to_who       TEXT NOT NULL DEFAULT '',   -- agent, role, 'local' or '' (anyone)
    priority     INTEGER NOT NULL DEFAULT 2, -- 0 highest .. 4 lowest
    status       TEXT NOT NULL DEFAULT 'open',
    holder       TEXT,
    lease_until  TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    parent_seq   INTEGER REFERENCES quests(seq),
    targets      TEXT NOT NULL DEFAULT '[]', -- graph node ids or files (JSON list)
    branch       TEXT,                       -- where the work lives, set on submit
    result       TEXT,
    reviewer     TEXT NOT NULL DEFAULT '',   -- who reviews it; '' = the holder's reviewed_by
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quests_status ON quests(status, priority, seq);
CREATE TABLE IF NOT EXISTS quest_events (
    seq        INTEGER NOT NULL REFERENCES quests(seq),
    at         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    event      TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_quest_events ON quest_events(seq, at);
"""


class QuestError(ValueError):
    """A move the rules do not allow (wrong state, not the holder, own review...)."""


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def quest_id(seq: int) -> str:
    """Format a quest sequence number as its public `Q-###` ID."""
    return f"Q-{seq:03d}"


def parse_id(qid: str | int) -> int:
    """Parse a numeric or `Q-###` quest ID into its sequence number."""
    text = str(qid).strip().upper().removeprefix("Q-").removeprefix("Q")
    if not text.isdigit():
        raise QuestError(f"not a quest id: {qid!r} (expected Q-007 or 7)")
    return int(text)


def questboard_enabled(repo_root: Path) -> bool:
    """On once the board exists (first `cognoia quest post`) or `questboard = true` in config."""
    return load_config(repo_root).questboard or (shared_data_dir(repo_root) / QUESTS_FILE).is_file()


def resolve_actor(client_name: str | None = None) -> str:
    """Who is acting: `COGNOIA_AGENT` (a nickname such as `claude-1`), else the MCP client's
    name (`claude-code`, `qwen-code`...), else `human` (the CLI)."""
    return (os.environ.get("COGNOIA_AGENT") or client_name or HUMAN).strip() or HUMAN


@dataclass
class Quest:
    """A quest record loaded from the shared board."""
    seq: int
    title: str
    body: str
    accept: str
    to: str
    priority: int
    status: str
    holder: str | None
    lease_until: str | None
    attempts: int
    parent: str | None
    targets: list[str]
    branch: str | None
    result: str | None
    created_by: str
    created_at: str
    updated_at: str
    reviewer: str = ""

    @property
    def id(self) -> str:
        """Return this quest's formatted public ID."""
        return quest_id(self.seq)

    @property
    def lease_expired(self) -> bool:
        """Whether this claimed quest's lease has expired."""
        return self.status == "claimed" and bool(self.lease_until) and self.lease_until < _iso(_now())

    def brief(self) -> dict[str, Any]:
        """Return the compact fields used to summarize this quest."""
        out: dict[str, Any] = {"id": self.id, "status": self.status, "p": self.priority, "title": self.title}
        if self.to:
            out["to"] = self.to
        if self.holder:
            out["holder"] = self.holder
        if self.lease_expired:
            out["lease"] = "expired"
        return out

    def full(self) -> dict[str, Any]:
        """Return the brief summary plus populated quest details."""
        out = self.brief()
        for key in ("body", "accept", "parent", "branch", "result", "lease_until"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        if self.targets:
            out["targets"] = self.targets
        if self.reviewer:
            out["reviewer"] = self.reviewer
        if self.attempts:
            out["attempts"] = self.attempts
        out["created_by"] = self.created_by
        return out


def _row_to_quest(r: sqlite3.Row) -> Quest:
    return Quest(
        seq=r["seq"],
        title=r["title"],
        body=r["body"],
        accept=r["accept"],
        to=r["to_who"],
        priority=r["priority"],
        status=r["status"],
        holder=r["holder"],
        lease_until=r["lease_until"],
        attempts=r["attempts"],
        parent=quest_id(r["parent_seq"]) if r["parent_seq"] else None,
        targets=json.loads(r["targets"] or "[]"),
        branch=r["branch"],
        result=r["result"],
        created_by=r["created_by"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        reviewer=r["reviewer"],
    )


def recipients(to: str | None) -> list[str]:
    """The names in a quest's `to`: one agent or role, or several separated by commas
    (`local-27b,local-9b`: any of them may take it, say, two local models)."""
    return [n for n in (part.strip() for part in (to or "").split(",")) if n]


class QuestBoard:
    """The board of one repository (shared by all its worktrees)."""

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        cfg = load_config(repo_root)
        self.roles: dict[str, str] = dict(cfg.quest_roles)
        self.lead: str = cfg.quest_lead
        self.reviewed_by = {
            name: a.reviewed_by if cfg.quest_cross_review else self.lead
            for name, a in cfg.quest_agents.items()
        }
        self.types: dict[str, str] = dict(cfg.quest_types)
        self.path = shared_data_dir(repo_root) / QUESTS_FILE
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), isolation_level=None)  # explicit BEGINs
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL;")
        self.conn.execute("PRAGMA busy_timeout = 5000;")
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.executescript(_SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Boards created before ADR-098 have no `reviewer` column."""
        if any(r["name"] == "reviewer" for r in self.conn.execute("PRAGMA table_info(quests)")):
            return
        try:
            self.conn.execute("ALTER TABLE quests ADD COLUMN reviewer TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as exc:  # another process added it first
            if "duplicate column" not in str(exc):
                raise

    def close(self) -> None:
        """Close the board's SQLite connection."""
        self.conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- reading -----------------------------------------------------------------------------

    def get(self, qid: str | int) -> Quest:
        """Return a quest by ID, raising `QuestError` if it does not exist."""
        row = self.conn.execute("SELECT * FROM quests WHERE seq = ?", (parse_id(qid),)).fetchone()
        if row is None:
            raise QuestError(f"no quest {quest_id(parse_id(qid))}")
        return _row_to_quest(row)

    def list(self, statuses: tuple[str, ...] | None = LIVE, holder: str | None = None) -> list[Quest]:
        """List quests matching the optional statuses and holder, ordered by priority."""
        sql, params = "SELECT * FROM quests", []
        clauses = []
        if statuses:
            clauses.append(f"status IN ({','.join('?' * len(statuses))})")
            params.extend(statuses)
        if holder:
            clauses.append("holder = ?")
            params.append(holder)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY priority, seq"
        return [_row_to_quest(r) for r in self.conn.execute(sql, params)]

    def events(self, qid: str | int) -> list[dict[str, str]]:
        """Return the recorded events for a quest in chronological order."""
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT at, actor, event, note FROM quest_events WHERE seq = ? ORDER BY at, rowid",
                (parse_id(qid),),
            )
        ]

    def role_of(self, actor: str) -> str | None:
        """Return the configured role for an actor, if any."""
        return self.roles.get(actor)

    def may_take(self, quest: Quest, actor: str) -> bool:
        """`to` empty, or it names the actor or the actor's role (`to` may list several)."""
        names = recipients(quest.to)
        return not names or actor in names or self.role_of(actor) in names

    def ready_for(self, actor: str) -> list[Quest]:
        """Quests this actor could claim now, best first."""
        return [
            q
            for q in self.list(("open", "claimed"))
            if (q.status == "open" or q.lease_expired) and self.may_take(q, actor)
        ]

    def reviewers(self, quest: Quest) -> list[str]:
        """Who is to review a quest: its own `reviewer`, else what the holder's runner entry says
        (the lead, or `reviewed_by` with cross review), never the holder; the lead when only the
        holder was named. Empty: anyone else."""
        names = recipients(quest.reviewer) or recipients(self.reviewed_by.get(quest.holder or ""))
        return [n for n in names if n != quest.holder] or ([self.lead] if names else [])

    def review_is_for(self, quest: Quest, actor: str) -> bool:
        """Whether the quest waits for this actor's review."""
        names = self.reviewers(quest)
        return quest.holder != actor and (not names or actor in names or self.role_of(actor) in names)

    # -- writing -----------------------------------------------------------------------------

    def _log(self, seq: int, actor: str, event: str, note: str = "") -> None:
        self.conn.execute(
            "INSERT INTO quest_events(seq, at, actor, event, note) VALUES (?, ?, ?, ?, ?)",
            (seq, _iso(_now()), actor, event, note),
        )

    def post(
        self,
        title: str,
        *,
        actor: str,
        body: str = "",
        accept: str = "",
        to: str = "",
        priority: int = 2,
        parent: str | None = None,
        targets: list[str] | None = None,
        reviewer: str = "",
    ) -> Quest:
        """Validate and store a new quest, then return its record."""
        if not title.strip():
            raise QuestError("a quest needs a title")
        ensure_no_secrets(title, body, accept)
        if not 0 <= priority <= 4:
            raise QuestError("priority goes from 0 (highest) to 4")
        to = self.types.get(to.strip(), to)  # a mission type names who does it
        parent_seq = parse_id(parent) if parent else None
        if parent_seq is not None:
            self.get(parent_seq)
        now = _iso(_now())
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                """INSERT INTO quests(title, body, accept, to_who, priority, parent_seq, targets,
                                      reviewer, created_by, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (title.strip(), body, accept, ",".join(recipients(to)), priority, parent_seq,
                 json.dumps(list(targets or [])), ",".join(recipients(reviewer)), actor, now, now),
            )
            seq = int(cur.lastrowid or 0)
            self._log(seq, actor, "post", ",".join(recipients(to)))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return self.get(seq)

    def _move(
        self,
        qid: str | int,
        actor: str,
        event: str,
        *,
        sets: dict[str, Any],
        where: str,
        where_params: tuple[Any, ...] = (),
        note: str = "",
        check: Callable[[Quest], None] | None = None,
    ) -> Quest:
        """One guarded transition: read, check the rules, UPDATE ... WHERE <state still holds>."""
        seq = parse_id(qid)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute("SELECT * FROM quests WHERE seq = ?", (seq,)).fetchone()
            if row is None:
                raise QuestError(f"no quest {quest_id(seq)}")
            quest = _row_to_quest(row)
            if check is not None:
                check(quest)
            sets = {**sets, "updated_at": _iso(_now())}
            assignments = ", ".join(f"{k} = ?" for k in sets)
            cur = self.conn.execute(
                f"UPDATE quests SET {assignments} WHERE seq = ? AND ({where})",
                (*sets.values(), seq, *where_params),
            )
            if cur.rowcount != 1:
                raise QuestError(f"{quest.id} is {quest.status}; cannot {event}")
            self._log(seq, actor, event, note)
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return self.get(seq)

    def claim(self, qid: str | int | None, *, actor: str, lease_hours: float = DEFAULT_LEASE_H) -> Quest:
        """Take a quest (or, with no id, the best ready one for this actor)."""
        if qid is None:
            ready = self.ready_for(actor)
            if not ready:
                raise QuestError(f"no quest ready for {actor}")
            qid = ready[0].seq
        now = _now()

        def check(q: Quest) -> None:
            if not self.may_take(q, actor):
                raise QuestError(f"{q.id} is for {q.to}, not {actor}")

        return self._move(
            qid, actor, "claim",
            sets={"status": "claimed", "holder": actor, "lease_until": _iso(now + timedelta(hours=lease_hours))},
            where="status = 'open' OR (status = 'claimed' AND lease_until < ?)",
            where_params=(_iso(now),),
            check=check,
        )

    def _holder_only(self, actor: str) -> Callable[[Quest], None]:
        def check(q: Quest) -> None:
            if q.holder != actor:
                raise QuestError(f"{q.id} is held by {q.holder or 'nobody'}, not {actor}")
        return check

    def note(self, qid: str | int, *, actor: str, note: str, lease_hours: float = DEFAULT_LEASE_H) -> Quest:
        """Progress note; from the holder it also renews the lease."""
        ensure_no_secrets(note)
        q = self.get(qid)
        if q.holder == actor and q.status == "claimed":
            return self._move(
                qid, actor, "note",
                sets={"lease_until": _iso(_now() + timedelta(hours=lease_hours))},
                where="status = 'claimed' AND holder = ?", where_params=(actor,), note=note,
            )
        self.conn.execute("BEGIN IMMEDIATE")
        self._log(q.seq, actor, "note", note)
        self.conn.execute("COMMIT")
        return q

    def submit(self, qid: str | int, *, actor: str, result: str, branch: str | None = None) -> Quest:
        """Submit the holder's result for review and return the updated quest."""
        if not result.strip():
            raise QuestError("submit needs a result: what was done and how to check it")
        ensure_no_secrets(result)
        return self._move(
            qid, actor, "submit",
            sets={"status": "review", "result": result, "branch": branch, "lease_until": None},
            where="status = 'claimed' AND holder = ?", where_params=(actor,),
            note=branch or "", check=self._holder_only(actor),
        )

    def _not_own(self, actor: str) -> Callable[[Quest], None]:
        def check(q: Quest) -> None:
            if q.holder == actor:
                raise QuestError(f"{actor} did {q.id}; someone else must review it")
            lead = self.lead in (actor, self.role_of(actor))
            if not (actor == HUMAN or lead or self.review_is_for(q, actor)):
                raise QuestError(f"{q.id} is to be reviewed by {' or '.join(self.reviewers(q))}, not {actor}")
        return check

    def set_reviewer(self, qid: str | int, *, actor: str, reviewer: str, note: str = "") -> Quest:
        """Say who reviews a live quest; whoever did it cannot choose."""
        names = ",".join(recipients(reviewer))
        if not names:
            raise QuestError("name a reviewer")
        ensure_no_secrets(note)

        def check(q: Quest) -> None:
            if q.holder == actor:
                raise QuestError(f"{actor} did {q.id}; someone else chooses its reviewer")
        return self._move(
            qid, actor, "reviewer", sets={"reviewer": names},
            where="status IN ('open', 'claimed', 'review', 'blocked')",
            note=f"{names}: {note}" if note else names, check=check,
        )

    def approve(self, qid: str | int, *, actor: str, note: str = "") -> Quest:
        """Approve a submitted quest and return it in the done state."""
        return self._move(
            qid, actor, "approve", sets={"status": "done"},
            where="status = 'review'", note=note, check=self._not_own(actor),
        )

    def reject(self, qid: str | int, *, actor: str, note: str) -> Quest:
        """Back to the holder (attempts + 1); blocked for a person at MAX_ATTEMPTS."""
        if not note.strip():
            raise QuestError("reject needs a note: what is missing")
        q = self.get(qid)
        attempts = q.attempts + 1
        status = "blocked" if attempts >= MAX_ATTEMPTS else "claimed"
        lease = None if status == "blocked" else _iso(_now() + timedelta(hours=DEFAULT_LEASE_H))
        return self._move(
            qid, actor, "reject" if status == "claimed" else "reject+block",
            sets={"status": status, "attempts": attempts, "lease_until": lease},
            where="status = 'review'", note=note, check=self._not_own(actor),
        )

    def release(self, qid: str | int, *, actor: str, note: str = "") -> Quest:
        """Return the holder's claimed quest to the open queue."""
        return self._move(
            qid, actor, "release", sets={"status": "open", "holder": None, "lease_until": None},
            where="status = 'claimed' AND holder = ?", where_params=(actor,),
            note=note, check=self._holder_only(actor),
        )

    def hand_over(self, qid: str | int, *, actor: str, to: str, note: str) -> Quest:
        """The holder's runner failed: open the quest again, for another runner."""
        ensure_no_secrets(note)
        return self._move(
            qid, actor, "fallback",
            sets={"status": "open", "holder": None, "lease_until": None, "to_who": to},
            where="status = 'claimed' AND holder = ?", where_params=(actor,),
            note=note, check=self._holder_only(actor),
        )

    def block(self, qid: str | int, *, actor: str, note: str) -> Quest:
        """Block an open, claimed, or review quest with a required note."""
        if not note.strip():
            raise QuestError("block needs a note: what it waits for")
        return self._move(
            qid, actor, "block", sets={"status": "blocked", "lease_until": None},
            where="status IN ('open', 'claimed', 'review')", note=note,
        )

    def reopen(self, qid: str | int, *, actor: str, note: str = "") -> Quest:
        """Reopen a blocked or cancelled quest and reset its claim fields."""
        return self._move(
            qid, actor, "reopen",
            sets={"status": "open", "holder": None, "lease_until": None, "attempts": 0},
            where="status IN ('blocked', 'cancelled')", note=note,
        )

    def cancel(self, qid: str | int, *, actor: str, note: str = "") -> Quest:
        """Cancel an active quest when called by its author or a person."""
        def check(q: Quest) -> None:
            if actor not in (q.created_by, HUMAN):
                raise QuestError(f"only {q.created_by} (who posted it) or a person can cancel {q.id}")
        return self._move(
            qid, actor, "cancel", sets={"status": "cancelled", "lease_until": None},
            where="status IN ('open', 'claimed', 'review', 'blocked')", note=note, check=check,
        )


def board_summary(board: QuestBoard, actor: str, limit: int = 12) -> dict[str, Any]:
    """Compact view for an agent: its quests, what it can take, what waits for review."""
    live = board.list(LIVE)
    mine = [q for q in live if q.holder == actor and q.status == "claimed"]
    ready = [q for q in board.ready_for(actor)][:limit]
    review = [q for q in live if q.status == "review" and board.review_is_for(q, actor)][:limit]
    out: dict[str, Any] = {"actor": actor}
    if board.role_of(actor):
        out["role"] = board.role_of(actor)
    out["mine"] = [q.brief() for q in mine]
    out["ready"] = [q.brief() for q in ready]
    out["to_review"] = [q.brief() for q in review]
    blocked = [q.brief() for q in live if q.status == "blocked"]
    if blocked:
        out["blocked"] = blocked
    elif not (mine or ready or review):
        # Said in words: small models retry three empty lists until their agent stops them.
        out["note"] = "Nothing for you to do; do not call the board again. Tell the user."
    return out


def quest_digest(repo_root: Path, actor: str | None = None) -> str:
    """One line for the start of a session: what waits on the board. Empty when there is no
    board yet (it is never created here) or nothing is live."""
    if not (shared_data_dir(repo_root) / QUESTS_FILE).is_file():
        return ""
    actor = actor or resolve_actor()
    try:
        with QuestBoard(repo_root) as board:
            live = board.list(LIVE)
            if not live:
                return ""
            mine = [q.id for q in live if q.holder == actor and q.status == "claimed"]
            ready = [q.id for q in board.ready_for(actor)]
            review = sum(1 for q in live if q.status == "review" and board.review_is_for(q, actor))
    except sqlite3.Error:
        return ""
    blocked = sum(1 for q in live if q.status == "blocked")
    parts = [f"{len(mine)} yours ({', '.join(mine[:3])})" if mine else "",
             f"{len(ready)} ready for {actor} ({', '.join(ready[:3])})" if ready else "",
             f"{review} to review" if review else "", f"{blocked} blocked" if blocked else ""]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    return f"QUESTS: {'; '.join(parts)}. See the `quest` tool (action=board) or `cognoia quest board`."


def quest_action(
    repo_root: Path,
    action: str,
    *,
    actor: str,
    id: str = "",
    title: str = "",
    body: str = "",
    accept: str = "",
    to: str = "",
    priority: int = 2,
    parent: str = "",
    targets: list[str] | None = None,
    note: str = "",
    branch: str = "",
    reviewer: str = "",
) -> dict[str, Any]:
    """Single entry point for the MCP tool (one schema for the whole board)."""
    with QuestBoard(repo_root) as board:
        try:
            if action == "board":
                return board_summary(board, actor)
            if action == "show":
                q = board.get(id)
                return {**q.full(), "events": board.events(id)[-10:]}
            if action == "post":
                from cognoia.quests.checks import uncommitted_warning

                q = board.post(title, actor=actor, body=body, accept=accept, to=to,
                               priority=priority, parent=parent or None, targets=targets,
                               reviewer=reviewer)
                if warning := uncommitted_warning(repo_root):
                    return {**q.full(), "warnings": [warning]}
            elif action == "claim":
                q = board.claim(id or None, actor=actor)
            elif action == "note":
                q = board.note(id, actor=actor, note=note)
            elif action == "submit":
                from cognoia.quests.checks import checked_submit  # git checks (ADR-088)

                q, warnings = checked_submit(board, id, actor=actor, result=note, branch=branch or None)
                if warnings:
                    return {**q.full(), "warnings": warnings}
            elif action == "approve":
                q = board.approve(id, actor=actor, note=note)
            elif action == "reject":
                q = board.reject(id, actor=actor, note=note)
            elif action == "release":
                q = board.release(id, actor=actor, note=note)
            elif action == "block":
                q = board.block(id, actor=actor, note=note)
            elif action == "cancel":
                q = board.cancel(id, actor=actor, note=note)
            else:
                return {"error": f"unknown action {action!r}",
                        "actions": "board|show|post|claim|note|submit|approve|reject|release|block|cancel"}
        except QuestError as exc:
            return {"error": str(exc)}
        return q.full()
