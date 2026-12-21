"""Operational health checks (`cognoia doctor`): integrity, schema, FTS5 drift, orphans.

Graph diagnostics (cycles, hubs) live in `ast_engine.graph_ops`; this module answers a
different question: *is the local Cognoia state itself trustworthy?* Problems here are
otherwise silent — e.g. a schema that did not migrate after `git pull`, memories whose
anchors point to another branch, or FTS5 rows drifting from the memory table.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from cognoia.ast_engine.indexer import find_stale_branches, prune_stale_branches
from cognoia.config import memory_db_path, structure_db_path
from cognoia.git_bridge.diff import get_git_context
from cognoia.git_bridge.hooks import NOEXEC_HINT, git_hooks_status
from cognoia.memory_engine.safety import find_secrets, redact_secrets, split_by_trust
from cognoia.storage.db import MEMORY_SCHEMA_VERSION, STRUCTURE_SCHEMA_VERSION, CognoiaDB

_RANK = {"ok": 0, "warn": 1, "error": 2}


def _check(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, **extra}


def _user_version(path: Path) -> int | None:
    if not path.exists():
        return None
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _split_target(target_id: str) -> tuple[str | None, str]:
    """`branch:path::sym` -> (`branch`, `path::sym`); plain paths -> (None, path)."""
    head = target_id.split("::", 1)[0]
    if ":" in head:
        branch, rest = target_id.split(":", 1)
        return branch, rest
    return None, target_id


def _short_anchor_candidate(db: CognoiaDB, branch: str, target: str, node_ids: set[str]) -> str | None:
    """Full id for a link saved as `path::sym` or a bare name, when it is unambiguous."""
    if "::" in target:
        full = f"{branch}:{target}"
        return full if full in node_ids else None
    matches = db.find_nodes_by_name(target, branch=branch)
    return matches[0]["id"] if len(matches) == 1 else None


def _git_hooks_check(repo_root: Path) -> dict[str, Any]:
    """`git:hooks`: the index only refreshes itself after commits if Git can run the hooks."""
    st = git_hooks_status(repo_root)
    if st is None:
        return _check("git:hooks", "ok", "not a Git repository")
    if st["ignored"]:
        return _check(
            "git:hooks", "warn",
            f"Cognoia hooks in .git/hooks are ignored: core.hooksPath points to {st['dir']}",
            fix="cognoia hooks git install (then remove the old blocks from .git/hooks)",
        )
    if not st["installed"]:
        return _check("git:hooks", "ok", "not installed (optional; the index refreshes on each query)",
                      fix="cognoia hooks git install")
    if st["not_executable"]:
        return _check("git:hooks", "warn", f"{len(st['not_executable'])} hooks in {st['dir']} are not executable. {NOEXEC_HINT}")
    if st["missing"]:
        return _check("git:hooks", "warn", f"missing in {st['dir']}: {', '.join(st['missing'])}",
                      fix="cognoia hooks git install")
    return _check("git:hooks", "ok", f"{len(st['installed'])} hooks active in {st['dir']}")


def run_health_check(repo_root: Path, *, fix: bool = False) -> dict[str, Any]:
    """Run all health checks; with `fix=True`, apply the safe automatic repairs."""
    root = repo_root.resolve()
    git_ctx = get_git_context(root)
    branch = git_ctx.branch
    checks: list[dict[str, Any]] = []
    fixed: list[str] = []

    pre_versions = {
        "structure": _user_version(structure_db_path(root)),
        "memory": _user_version(memory_db_path(root)),
    }
    if pre_versions["structure"] is None:
        checks.append(
            _check("index", "error", "No `.cognoia/structure.db` found. Run `cognoia init`.")
        )

    with CognoiaDB(root, enable_vec=False) as db:
        # 1. SQLite integrity
        for label, conn in (("structure.db", db.struct_conn), ("memory.db", db.mem_conn)):
            res = conn.execute("PRAGMA quick_check").fetchone()[0]
            checks.append(
                _check(f"sqlite:{label}", "ok" if res == "ok" else "error", f"quick_check={res}")
            )

        # 2. Schema version / migration
        for label, before, expected, conn in (
            ("structure", pre_versions["structure"], STRUCTURE_SCHEMA_VERSION, db.struct_conn),
            ("memory", pre_versions["memory"], MEMORY_SCHEMA_VERSION, db.mem_conn),
        ):
            now = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if now < expected:
                checks.append(_check(f"schema:{label}", "error", f"v{now} < expected v{expected}"))
            elif before is not None and before < expected:
                checks.append(
                    _check(f"schema:{label}", "ok", f"migrated v{before} -> v{now} during this check")
                )
            else:
                checks.append(_check(f"schema:{label}", "ok", f"v{now}"))

        # 3. FTS5 integrity + drift
        try:
            db.struct_conn.execute("INSERT INTO search_fts(search_fts) VALUES('integrity-check')")
            checks.append(_check("fts5:integrity", "ok", "search_fts integrity-check passed"))
        except sqlite3.DatabaseError as exc:
            checks.append(
                _check("fts5:integrity", "error", f"{exc}", fix="cognoia index --full")
            )

        live = {
            r["id"]: r
            for r in db.mem_conn.execute(
                "SELECT id, title, body FROM memories WHERE status != 'superseded'"
            )
        }
        fts_mem = {
            r["entity_id"]
            for r in db.struct_conn.execute(
                "SELECT entity_id FROM search_fts WHERE entity_type = 'memory'"
            )
        }
        missing = sorted(set(live) - fts_mem)
        extra = sorted(fts_mem - set(live))
        if missing or extra:
            status = "warn"
            if fix:
                db.sync_fts_ids(rebuild=True)
                db.fts_delete("memory", extra)
                for mid in missing:
                    db.fts_insert("memory", mid, live[mid]["title"], live[mid]["body"])
                db.struct_conn.commit()
                fixed.append(f"fts5: +{len(missing)} / -{len(extra)} memory rows")
                status = "ok"
            checks.append(
                _check(
                    "fts5:memory_drift",
                    status,
                    f"{len(missing)} live memories not searchable, {len(extra)} stale search rows",
                    fix="cognoia doctor --fix",
                )
            )
        else:
            checks.append(_check("fts5:memory_drift", "ok", "memory search index in sync"))

        orphan_code = db.struct_conn.execute(
            """
            SELECT COUNT(*) FROM search_fts s
            WHERE s.entity_type = 'code'
              AND NOT EXISTS (SELECT 1 FROM code_nodes c WHERE c.id = s.entity_id)
            """
        ).fetchone()[0]
        checks.append(
            _check(
                "fts5:code_drift",
                "warn" if orphan_code else "ok",
                f"{orphan_code} search rows point to deleted code nodes",
                **({"fix": "cognoia index --full"} if orphan_code else {}),
            )
        )

        # 4. Index freshness
        state = db.get_index_state(branch)
        if state is None:
            checks.append(
                _check("index:freshness", "warn", f"branch `{branch}` never indexed", fix="cognoia index")
            )
        elif git_ctx.is_git and state["last_commit_sha"] != git_ctx.head_sha:
            checks.append(
                _check(
                    "index:freshness",
                    "warn",
                    f"indexed at {state['last_commit_sha'][:8]}, HEAD is {git_ctx.head_sha[:8]}",
                    fix="cognoia index --diff",
                )
            )
        else:
            checks.append(_check("index:freshness", "ok", f"up to date ({state['updated_at']})"))

        # 4b. Graphs of branches that were deleted (they leak into nothing, but waste space)

        stale_branches = find_stale_branches(db, root, branch)
        if stale_branches and fix:
            prune_stale_branches(db, root, branch)
            checks.append(
                _check("index:stale_branches", "ok", f"removed graph of deleted branches: {', '.join(stale_branches)}")
            )
        else:
            checks.append(
                _check(
                    "index:stale_branches",
                    "warn" if stale_branches else "ok",
                    (
                        f"graph kept for deleted branches: {', '.join(stale_branches)}"
                        if stale_branches
                        else "no graph left from deleted branches"
                    ),
                    **({"fix": "cognoia doctor --health --fix"} if stale_branches else {}),
                )
            )

        # 4c. Secrets: every version counts, superseded ones stay in the (shared) memory.db

        all_memories = db.list_memories()
        leaking = [m for m in all_memories if find_secrets(m.title, m.body)]
        if leaking and fix:
            for m in leaking:
                db.replace_memory_text(m.id, redact_secrets(m.title), redact_secrets(m.body))
            checks.append(
                _check(
                    "memory:secrets",
                    "warn",
                    f"redacted secrets in {len(leaking)} memories; rotate those credentials "
                    "(older copies of memory.db remain in Git history)",
                )
            )
        else:
            checks.append(
                _check(
                    "memory:secrets",
                    "error" if leaking else "ok",
                    (
                        f"{len(leaking)} memories look like they contain secrets: "
                        + ", ".join(m.id for m in leaking[:5])
                        if leaking
                        else "no secrets found in any memory version"
                    ),
                    **({"fix": "cognoia doctor --health --fix (redacts), then rotate the secret"} if leaking else {}),
                )
            )

        # 4d. Unverified memories (imported, pulled or edited outside this machine)
        live = [m for m in all_memories if m.status in ("active", "stale", "needs_review")]
        _, unverified = split_by_trust(db, live)
        checks.append(
            _check(
                "memory:unverified",
                "warn" if unverified else "ok",
                (
                    f"{len(unverified)} memories not verified on this machine (not given to agents)"
                    if unverified
                    else "all live memories verified on this machine"
                ),
                **({"fix": "cognoia memory review"} if unverified else {}),
            )
        )

        # 5. Memory anchors (orphans, other-branch anchors)
        node_ids = {r[0] for r in db.struct_conn.execute("SELECT id FROM code_nodes")}
        file_paths = {r[0] for r in db.struct_conn.execute("SELECT path FROM files WHERE branch = ?", (branch,))}
        links = db.mem_conn.execute(
            """
            SELECT ml.memory_id, ml.target_id, ml.target_kind, ml.relation, m.title
            FROM memory_links ml JOIN memories m ON m.id = ml.memory_id
            WHERE m.status != 'superseded'
              AND m.kind != 'session_summary'  -- a handoff's file list is informational
            """
        ).fetchall()
        orphans: list[dict[str, Any]] = []
        rebound = 0
        for ln in links:
            tid = ln["target_id"]
            if tid in node_ids or tid in file_paths:
                continue
            t_branch, rest = _split_target(tid)
            if t_branch is None and ln["target_kind"] == "node":  # short id or bare name, saved unresolved
                candidate = _short_anchor_candidate(db, branch, rest, node_ids)
            else:
                candidate = f"{branch}:{rest}" if t_branch and t_branch != branch else None
            if candidate and candidate in node_ids:
                if fix:
                    db.mem_conn.execute(
                        "UPDATE OR IGNORE memory_links SET target_id = ? "
                        "WHERE memory_id = ? AND target_id = ? AND relation = ?",
                        (candidate, ln["memory_id"], tid, ln["relation"]),
                    )
                    rebound += 1
                    continue
                orphans.append({"memory_id": ln["memory_id"], "title": ln["title"], "target_id": tid, "rebind_to": candidate})
            else:
                orphans.append({"memory_id": ln["memory_id"], "title": ln["title"], "target_id": tid})
        if rebound:
            db.mem_conn.commit()
            fixed.append(f"anchors: rebound {rebound} link(s) to branch `{branch}`")
        checks.append(
            _check(
                "memory:orphan_anchors",
                "warn" if orphans else "ok",
                f"{len(orphans)} anchor(s) point to symbols missing from the graph"
                + (f" ({sum(1 for o in orphans if 'rebind_to' in o)} fixable via --fix)" if orphans else ""),
                items=orphans[:20],
            )
        )

        unanchored = db.mem_conn.execute(
            """
            SELECT id, title FROM memories m
            WHERE status != 'superseded' AND scope != 'global' AND kind != 'session_summary'
              AND NOT EXISTS (SELECT 1 FROM memory_links ml WHERE ml.memory_id = m.id)
            """
        ).fetchall()
        checks.append(
            _check(
                "memory:unanchored",
                "warn" if unanchored else "ok",
                f"{len(unanchored)} non-global memories without any anchor (never go stale)",
                items=[{"memory_id": r["id"], "title": r["title"]} for r in unanchored[:20]],
            )
        )

        # 6. Topic conflicts: >1 live memory under one topic_key
        conflicts = db.mem_conn.execute(
            """
            SELECT topic_key, COUNT(*) AS n FROM memories
            WHERE topic_key IS NOT NULL AND status != 'superseded'
            GROUP BY topic_key HAVING n > 1
            """
        ).fetchall()
        checks.append(
            _check(
                "memory:topic_conflicts",
                "warn" if conflicts else "ok",
                f"{len(conflicts)} topic(s) with more than one live memory"
                + (" — review with `memory_ops(action='compare')`" if conflicts else ""),
                items=[{"topic_key": r["topic_key"], "live": r["n"]} for r in conflicts],
            )
        )

        broken_chain = db.mem_conn.execute(
            """
            SELECT COUNT(*) FROM memories m
            WHERE supersedes_id IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM memories p WHERE p.id = m.supersedes_id)
            """
        ).fetchone()[0]
        checks.append(
            _check(
                "memory:version_chain",
                "warn" if broken_chain else "ok",
                f"{broken_chain} memories supersede an id that does not exist",
            )
        )

        by_status = Counter(r[0] for r in db.mem_conn.execute("SELECT status FROM memories"))
        by_kind = Counter(
            r[0] for r in db.mem_conn.execute("SELECT kind FROM memories WHERE status != 'superseded'")
        )
        pending = by_status.get("stale", 0) + by_status.get("needs_review", 0)
        checks.append(
            _check(
                "memory:staleness",
                "warn" if pending else "ok",
                f"{pending} memories waiting for review",
                **({"fix": "cognoia stale"} if pending else {}),
            )
        )
        stats = db.stats(branch=branch)

    checks.append(_git_hooks_check(repo_root))

    overall = max((c["status"] for c in checks), key=_RANK.__getitem__, default="ok")
    return {
        "status": overall,
        "branch": branch,
        "checks": checks,
        "fixed": fixed,
        "counts": {
            "files": stats["files"],
            "nodes": stats["nodes"],
            "edges": stats["edges"],
            "memories_by_status": dict(by_status),
            "live_memories_by_kind": dict(by_kind),
        },
    }
