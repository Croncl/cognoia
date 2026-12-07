"""Consolidated 7-tool FastMCP server and pure-Python service layer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cognoia.agents.claude_hooks import _working_tree_snapshot
from cognoia.ast_engine.graph_ops import (
    analyze_graph_diagnostics,
    build_nx_graph,
    god_nodes,
    node_centrality_profile,
    shortest_path,
)
from cognoia.ast_engine.refresh import RefreshResult, refresh_working_tree
from cognoia.config import cognoia_dir, load_config
from cognoia.git_bridge.diff import get_git_context
from cognoia.memory_engine.embeddings import EmbedderProtocol, get_embedder
from cognoia.memory_engine.lifecycle import (
    get_history,
    revalidate_memory,
    store_memory,
    store_session_summary,
    supersede_memory,
)
from cognoia.memory_engine.protocol import (
    build_protocol_body,
    compare_memories,
    judge_memories,
    protocol_gaps,
    suggest_topic_key,
)
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.memory_engine.safety import WITHHELD, SecretDetectedError, load_trust
from cognoia.storage.db import CognoiaDB
from cognoia.storage.health import run_health_check


def _update_session_state(repo_root: Path, **changes: Any) -> None:
    state_path = cognoia_dir(repo_root) / "session_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data.update(changes)
    state_path.write_text(json.dumps(data), encoding="utf-8")


def _mark_graph_queried(repo_root: Path) -> None:
    _update_session_state(repo_root, graph_queried=True)


STALE_NOTE = (
    "Files marked `stale` changed since indexing and could not be refreshed now: "
    "their line ranges may be off; confirm with a short read."
)


def _flag_stale(result: dict[str, Any], refresh: RefreshResult, *lists: str) -> None:
    """Mark entries whose file changed on disk but not in the graph (ADR-035)."""
    if not refresh.stale:
        return
    stale = set(refresh.stale)
    flagged = False
    for key in lists:
        for entry in result.get(key) or []:
            if entry.get("file_path") in stale:
                entry["stale"] = True
                flagged = True
    if flagged:
        result["note"] = STALE_NOTE


class CognoiaToolService:
    """Implements the 6 consolidated Cognoia agent tools over `structure.db` and `memory.db`."""

    def __init__(
        self,
        repo_root: Path,
        *,
        embedder: EmbedderProtocol | None = None,
        hub_degree_threshold: int = 12,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self.cfg = load_config(self.repo_root)
        self.embedder = embedder if embedder is not None else get_embedder(self.cfg)
        self.hub_degree_threshold = hub_degree_threshold

    def _open_db(self) -> CognoiaDB:
        return CognoiaDB(self.repo_root, config=self.cfg, enable_vec=self.cfg.vec_enabled)

    def _refresh(self, db: CognoiaDB, branch: str) -> RefreshResult:
        """Bring uncommitted edits into the graph before answering (no embeddings)."""
        return refresh_working_tree(self.repo_root, db, branch, self.cfg)

    def _resolve_target_nodes(
        self, db: CognoiaDB, branch: str, target: str
    ) -> list[dict[str, Any]]:
        exact = db.get_node(target)
        if exact is not None:
            return [dict(exact)]

        by_name = db.find_nodes_by_name(target, branch=branch)
        if by_name:
            return [dict(r) for r in by_name]

        # Match file path
        file_node = db.get_node(f"{branch}:{target}::<file>")
        if file_node is not None:
            return [dict(file_node)]

        rows = db.struct_conn.execute(
            """
            SELECT cn.*, f.path AS file_path
            FROM code_nodes cn
            JOIN files f ON f.id = cn.file_id
            WHERE cn.branch = ? AND f.path = ?
            ORDER BY cn.start_line ASC
            """,
            (branch, target),
        ).fetchall()
        return [dict(r) for r in rows]

    def inspect_context(self, target: str, depth: int = 1) -> dict[str, Any]:
        """Inspect a symbol or file: signature, line range, filtered neighbors, and memories."""
        _mark_graph_queried(self.repo_root)
        git_ctx = get_git_context(self.repo_root)
        depth = max(1, min(depth, 3))

        with self._open_db() as db:
            refresh = self._refresh(db, git_ctx.branch)
            nodes = self._resolve_target_nodes(db, git_ctx.branch, target)
            if not nodes:
                return {"found": False, "target": target, "branch": git_ctx.branch}

            graph = build_nx_graph(db, git_ctx.branch)
            primary = nodes[0]
            primary_id = primary["id"]

            # BFS neighbors up to `depth`, suppressing god-node hubs unless target itself
            neighbors: list[dict[str, Any]] = []
            visited = {primary_id}
            frontier = [primary_id]
            for _ in range(depth):
                next_frontier: list[str] = []
                for nid in frontier:
                    if nid not in graph:
                        continue
                    for nbr in list(graph.successors(nid)) + list(graph.predecessors(nid)):
                        if nbr in visited:
                            continue
                        visited.add(nbr)
                        if graph.degree(nbr) >= self.hub_degree_threshold:
                            continue
                        ndata = graph.nodes[nbr]
                        edge_data = graph.get_edge_data(nid, nbr) or graph.get_edge_data(nbr, nid) or {}
                        direction = "outgoing" if graph.has_edge(nid, nbr) else "incoming"
                        neighbors.append(
                            {
                                "id": nbr,
                                "name": ndata.get("name"),
                                "kind": ndata.get("kind"),
                                "file_path": ndata.get("file_path"),
                                "start_line": ndata.get("start_line"),
                                "end_line": ndata.get("end_line"),
                                "edge_type": edge_data.get("edge_type"),
                                "direction": direction,
                            }
                        )
                        next_frontier.append(nbr)
                frontier = next_frontier

            # Collect memories anchored to target or its file
            active_memories: list[dict[str, Any]] = []
            staleness_alerts: list[dict[str, Any]] = []
            seen_mems: set[str] = set()
            lookup_ids = [n["id"] for n in nodes] + [f"{git_ctx.branch}:{primary['file_path']}::<file>"]
            trust = load_trust(db)
            for tid in dict.fromkeys(lookup_ids):
                for m in db.get_memories_for_target(tid):
                    if m["id"] in seen_mems:
                        continue
                    seen_mems.add(m["id"])
                    verified = trust.is_trusted(m)
                    entry = {
                        "id": m["id"],
                        "kind": m["kind"],
                        "title": m["title"],
                        "body": m["body"] if verified else WITHHELD,
                        "status": m["status"],
                        "relation": m["relation"],
                        "verified": verified,
                    }
                    if m["status"] == "active":
                        active_memories.append(entry)
                    else:
                        staleness_alerts.append(entry)

            db.record_memory_events(
                [e["id"] for e in active_memories + staleness_alerts if e["verified"]],
                "surfaced",
                "inspect_context",
            )
            result = {
                "found": True,
                "branch": git_ctx.branch,
                "centrality": node_centrality_profile(graph, primary_id),
                "targets": [
                    {
                        "id": n["id"],
                        "kind": n["kind"],
                        "name": n["name"],
                        "signature": n["signature"],
                        "file_path": n["file_path"],
                        "start_line": n["start_line"],
                        "end_line": n["end_line"],
                    }
                    for n in nodes[:5]
                ],
                "neighbors": neighbors[:15],
                "memories": active_memories,
                "staleness_alerts": staleness_alerts,
            }
            _flag_stale(result, refresh, "targets", "neighbors")
            payload_tokens = max(1, (len(json.dumps(result, ensure_ascii=False)) + 3) // 4)
            slice_tokens = db.estimate_line_slice_tokens(
                primary["file_path"], primary["start_line"], primary["end_line"]
            )
            baseline = db.estimate_files_tokens(
                [n["file_path"] for n in nodes[:5] if n.get("file_path")]
            )
            db.record_telemetry(
                "inspect_context",
                tokens_delivered=payload_tokens + slice_tokens,
                baseline_tokens=max(payload_tokens + slice_tokens, baseline),
            )
            return result

    def query_brain(
        self,
        question: str,
        scope: str = "all",
        limit: int = 6,
    ) -> dict[str, Any]:
        """Hybrid search returning compact titles/summaries and line ranges (no full files)."""
        _mark_graph_queried(self.repo_root)
        git_ctx = get_git_context(self.repo_root)
        with self._open_db() as db:
            refresh = self._refresh(db, git_ctx.branch)
            retriever = HybridRetriever(db, embedder=self.embedder)
            res = retriever.search(
                question,
                branch=git_ctx.branch,
                scope=scope,
                limit=limit,
            )
            trust = load_trust(db)
            unverified_ids = {
                h.entity_id
                for h in res.hits
                if h.entity_type == "memory"
                and not ((m := db.get_memory(h.entity_id)) is not None and trust.is_trusted(m))
            }
            db.record_memory_events(
                [h.entity_id for h in res.hits if h.entity_type == "memory" and h.entity_id not in unverified_ids],
                "surfaced",
                "query_brain",
            )
            result = {
                "confidence": res.confidence,
                "branch": git_ctx.branch,
                "hits": [
                    {
                        "entity_type": h.entity_type,
                        "entity_id": h.entity_id,
                        "title": h.title,
                        "summary": WITHHELD if h.entity_id in unverified_ids else h.summary,
                        **({"verified": False} if h.entity_id in unverified_ids else {}),
                        "file_path": h.file_path,
                        "start_line": h.start_line,
                        "end_line": h.end_line,
                        "status": h.status,
                        "match_reason": h.match_reason,
                    }
                    for h in res.hits
                ],
            }
            _flag_stale(result, refresh, "hits")
            payload_tokens = max(1, (len(json.dumps(result, ensure_ascii=False)) + 3) // 4)
            hit_files = [h["file_path"] for h in result["hits"] if h.get("file_path")]
            baseline = db.estimate_files_tokens(hit_files) if hit_files else payload_tokens
            db.record_telemetry(
                "query_brain",
                tokens_delivered=payload_tokens,
                baseline_tokens=max(payload_tokens, baseline),
                gated_skip=1 if res.confidence == "MISS" else 0,
            )
            return result

    def trace_path(self, src: str, dst: str) -> dict[str, Any]:
        """Find shortest path with confidence tags and reverse impact callers for `src`."""
        _mark_graph_queried(self.repo_root)
        git_ctx = get_git_context(self.repo_root)
        with self._open_db() as db:
            self._refresh(db, git_ctx.branch)
            src_nodes = self._resolve_target_nodes(db, git_ctx.branch, src)
            dst_nodes = self._resolve_target_nodes(db, git_ctx.branch, dst)
            if not src_nodes or not dst_nodes:
                return {"found": False, "src": src, "dst": dst, "affected": []}

            src_id = src_nodes[0]["id"]
            dst_id = dst_nodes[0]["id"]
            path_info = shortest_path(db, git_ctx.branch, src_id, dst_id)

            graph = build_nx_graph(db, git_ctx.branch)
            affected: list[dict[str, Any]] = []
            if src_id in graph:
                for pred in graph.predecessors(src_id):
                    edata = graph.get_edge_data(pred, src_id) or {}
                    ndata = graph.nodes[pred]
                    affected.append(
                        {
                            "id": pred,
                            "name": ndata.get("name"),
                            "file_path": ndata.get("file_path"),
                            "edge_type": edata.get("edge_type"),
                            "confidence": edata.get("confidence", "INFERRED"),
                        }
                    )

            result = {
                **path_info,
                "src_id": src_id,
                "dst_id": dst_id,
                "affected": affected[:15],
            }
            payload_tokens = max(1, (len(json.dumps(result, ensure_ascii=False)) + 3) // 4)
            db.record_telemetry(
                "trace_path",
                tokens_delivered=payload_tokens,
                baseline_tokens=payload_tokens,
                tokens_saved_est=0,
            )
            return result

    def graph_overview(self, mode: str = "stats") -> dict[str, Any]:
        """Inspect `hubs`, `clusters`, `stats`, or `diagnostics` for the current branch."""
        git_ctx = get_git_context(self.repo_root)
        if mode == "health":
            return {"mode": "health", **run_health_check(self.repo_root)}
        with self._open_db() as db:
            if mode == "diagnostics":
                result: dict[str, Any] = {
                    "mode": "diagnostics",
                    **analyze_graph_diagnostics(db, git_ctx.branch),
                }
            elif mode == "hubs":
                result = {"mode": "hubs", "branch": git_ctx.branch, "hubs": god_nodes(db, git_ctx.branch)}
            elif mode == "clusters":
                rows = db.struct_conn.execute(
                    """
                    SELECT cn.community_id, cn.name, cn.kind, f.path AS file_path
                    FROM code_nodes cn
                    JOIN files f ON f.id = cn.file_id
                    WHERE cn.branch = ? AND cn.kind != 'file'
                    ORDER BY cn.community_id ASC, cn.degree_score DESC
                    """,
                    (git_ctx.branch,),
                ).fetchall()
                clusters: dict[int, list[dict[str, str]]] = {}
                for r in rows:
                    cid = int(r["community_id"] or 0)
                    clusters.setdefault(cid, []).append(
                        {"name": r["name"], "kind": r["kind"], "file_path": r["file_path"]}
                    )
                formatted = [
                    {
                        "community_id": cid,
                        "label": "/".join(
                            dict.fromkeys(Path(m["file_path"]).parts[0] for m in members[:3])
                        )
                        + f": {', '.join(m['name'] for m in members[:3])}",
                        "size": len(members),
                        "top_symbols": members[:5],
                    }
                    for cid, members in sorted(clusters.items())
                ]
                result = {"mode": "clusters", "branch": git_ctx.branch, "clusters": formatted}
            else:
                base_stats = db.stats(branch=git_ctx.branch)
                lang_rows = db.struct_conn.execute(
                    "SELECT COALESCE(language, kind) AS lang, COUNT(*) AS cnt FROM files WHERE branch = ? GROUP BY lang",
                    (git_ctx.branch,),
                ).fetchall()
                edge_rows = db.struct_conn.execute(
                    """
                    SELECT ce.edge_type, COUNT(*) AS cnt
                    FROM code_edges ce
                    JOIN code_nodes cn ON cn.id = ce.src_id
                    WHERE cn.branch = ?
                    GROUP BY ce.edge_type
                    """,
                    (git_ctx.branch,),
                ).fetchall()
                result = {
                    "mode": "stats",
                    "branch": git_ctx.branch,
                    **base_stats,
                    "languages": {r["lang"]: int(r["cnt"]) for r in lang_rows},
                    "edge_distribution": {r["edge_type"]: int(r["cnt"]) for r in edge_rows},
                }

            payload_tokens = max(1, (len(json.dumps(result, ensure_ascii=False)) + 3) // 4)
            db.record_telemetry(
                "graph_overview",
                tokens_delivered=payload_tokens,
                baseline_tokens=payload_tokens,
                tokens_saved_est=0,
            )
            return result

    def remember(
        self,
        kind: str,
        title: str,
        body: str = "",
        targets: list[str] | None = None,
        scope: str = "symbol",
        supersedes_id: str | None = None,
        topic_key: str | None = None,
        what: str | None = None,
        why: str | None = None,
        where: str | None = None,
        learned: str | None = None,
    ) -> dict[str, Any]:
        """Persist a memory following the Memory Protocol (What / Why / Where / Learned)."""
        if any((what, why, where, learned)):
            structured = build_protocol_body(what, why, where, learned)
            body = f"{structured}\n\n{body.strip()}" if body.strip() else structured
        if not body.strip():
            return {"error": "Provide `body` or the protocol fields what/why/where/learned."}

        git_ctx = get_git_context(self.repo_root)
        target_kind = "file" if scope == "module" else "node"
        links = [
            {"target_id": t, "target_kind": target_kind, "relation": "ABOUT"}
            for t in (targets or [])
        ]
        with self._open_db() as db:
            self._refresh(db, git_ctx.branch)  # anchors may be symbols created minutes ago
            known = {t for t in (targets or []) if db.get_node(t) is not None}
            if scope == "module":
                files = db.get_files_map(git_ctx.branch)
                known |= {t for t in (targets or []) if t in files}
            try:
                mem_id = store_memory(
                    db,
                    kind=kind,
                    title=title,
                    body=body,
                    branch=git_ctx.branch,
                    commit_sha=git_ctx.head_sha,
                    scope=scope,
                    targets=links,
                    supersedes_id=supersedes_id,
                    embedder=self.embedder,
                    topic_key=topic_key,
                )
            except SecretDetectedError as exc:
                return {"error": str(exc), "secret_types": exc.kinds}
            stored = db.get_memory(mem_id)
            # edits up to now are covered by this memory: count from here on (ADR-035)
            _update_session_state(
                self.repo_root, edited_since_memory=[], seen_hashes=_working_tree_snapshot(self.repo_root)
            )
            result: dict[str, Any] = {
                "memory_id": mem_id,
                "branch": git_ctx.branch,
                "commit_sha": git_ctx.head_sha,
                "topic_key": stored.topic_key if stored else None,
                "version": stored.version if stored else 1,
                "superseded": stored.supersedes_id if stored else None,
            }
            warnings: list[str] = []
            gaps = protocol_gaps(body, kind)
            if gaps:
                warnings.append(f"Memory Protocol: missing {', '.join(gaps)}.")
            unknown = sorted(set(targets or []) - known)
            if unknown:
                warnings.append(f"Anchors not found in the current graph (will never go stale): {unknown}")
            if not topic_key:
                sug = suggest_topic_key(db, title, body, kind=kind, targets=targets, limit=3)
                if sug["reuse_existing"]:
                    warnings.append(
                        f"Similar topic `{sug['recommended']}` exists; consider "
                        "memory_ops(action='compare') or re-saving with that topic_key."
                    )
            if warnings:
                result["warnings"] = warnings
            return result

    def session_summary(
        self,
        goal: str,
        discoveries: list[str] | None = None,
        completed: list[str] | None = None,
        next_steps: list[str] | None = None,
        files: list[str] | None = None,
    ) -> dict[str, Any]:
        """Store the end-of-session handoff; it replaces the previous one for this branch."""
        git_ctx = get_git_context(self.repo_root)
        with self._open_db() as db:
            try:
                mem_id = store_session_summary(
                    db,
                    branch=git_ctx.branch,
                    goal=goal,
                    discoveries=discoveries,
                    completed=completed,
                    next_steps=next_steps,
                    files=files,
                    commit_sha=git_ctx.head_sha,
                    embedder=self.embedder,
                )
            except SecretDetectedError as exc:
                return {"error": str(exc), "secret_types": exc.kinds}
            stored = db.get_memory(mem_id)
        return {
            "memory_id": mem_id,
            "topic_key": stored.topic_key if stored else None,
            "version": stored.version if stored else 1,
            "note": "Injected automatically at the next SessionStart (and after compaction).",
        }

    def memory_ops(
        self,
        action: str,
        memory_id: str | None = None,
        reason: str | None = None,
        other_id: str | None = None,
        verdict: str | None = None,
        query: str | None = None,
        topic_key: str | None = None,
    ) -> dict[str, Any]:
        """Memory lifecycle and curation.

        history|confirm|supersede (memory_id) · topics · suggest_topic (query) ·
        compare (memory_id, other_id) · judge (memory_id=winner, other_id=loser, verdict).
        """
        with self._open_db() as db:
            if action == "topics":
                return {"action": "topics", "topics": db.list_topics()}
            if action == "suggest_topic":
                if not query:
                    return {"error": "suggest_topic needs `query` (the memory title or subject)."}
                return {"action": "suggest_topic", **suggest_topic_key(db, query)}
            if not memory_id:
                return {"error": f"action `{action}` needs `memory_id`."}
            if action in ("compare", "judge") and not other_id:
                return {"error": f"action `{action}` needs `other_id`."}
            if action == "compare":
                return {"action": "compare", **compare_memories(db, memory_id, other_id or "")}
            if action in ("confirm", "supersede") and memory_id:
                event = "confirmed" if action == "confirm" else "superseded"
                db.record_memory_events([memory_id], event, "memory_ops")
            if action == "judge" and verdict and memory_id:
                db.record_memory_events([other_id or ""], f"judged_{verdict}", "memory_ops")
                db.record_memory_events([memory_id], "judge_winner", "memory_ops")
            if action == "judge":
                if not verdict:
                    return {"error": "judge needs `verdict`: supersedes|duplicate|related|unrelated."}
                return {
                    "action": "judge",
                    **judge_memories(db, memory_id, other_id or "", verdict, topic_key=topic_key),
                }
            if action == "history":
                chain = get_history(db, memory_id)
                trust = load_trust(db)
                return {
                    "action": "history",
                    "memory_id": memory_id,
                    "versions": [
                        {
                            "id": m.id,
                            "version": m.version,
                            "status": m.status,
                            "title": m.title,
                            "body": m.body if trust.is_trusted(m) else WITHHELD,
                            "topic_key": m.topic_key,
                            "commit_sha": m.commit_sha,
                            "created_at": m.created_at,
                        }
                        for m in chain
                    ],
                }
            if action == "confirm":
                updated = revalidate_memory(db, memory_id)
                return {
                    "action": "confirm",
                    "memory_id": memory_id,
                    "status": updated.status if updated else "not_found",
                    "revalidated_at": updated.revalidated_at if updated else None,
                }
            if action == "supersede":
                supersede_memory(db, memory_id, reason=reason)
                return {
                    "action": "supersede",
                    "memory_id": memory_id,
                    "status": "superseded",
                    "reason": reason,
                }
            return {"error": f"Unknown action: {action}"}


def create_mcp_server(repo_root: Path):
    """Build a FastMCP server exposing the 7 consolidated Cognoia tools."""
    from fastmcp import FastMCP  # type: ignore[import-not-found]

    mcp = FastMCP("cognoia")
    svc = CognoiaToolService(repo_root)

    @mcp.tool()
    def inspect_context(target: str, depth: int = 1) -> dict[str, Any]:
        """Return symbol/file signature, line range, neighbors, and anchored memories."""
        return svc.inspect_context(target=target, depth=depth)

    @mcp.tool()
    def query_brain(question: str, scope: str = "all", limit: int = 6) -> dict[str, Any]:
        """Hybrid search across code nodes and memories with confidence gating."""
        return svc.query_brain(question=question, scope=scope, limit=limit)

    @mcp.tool()
    def trace_path(src: str, dst: str) -> dict[str, Any]:
        """Shortest dependency path between two symbols plus reverse impact callers."""
        return svc.trace_path(src=src, dst=dst)

    @mcp.tool()
    def graph_overview(mode: str = "stats") -> dict[str, Any]:
        """Overview: mode='stats' | 'hubs' | 'clusters' | 'diagnostics' | 'health' (DB self-check)."""
        return svc.graph_overview(mode=mode)

    @mcp.tool()
    def remember(
        kind: str,
        title: str,
        what: str | None = None,
        why: str | None = None,
        where: str | None = None,
        learned: str | None = None,
        targets: list[str] | None = None,
        topic_key: str | None = None,
        scope: str = "symbol",
        supersedes_id: str | None = None,
        body: str = "",
    ) -> dict[str, Any]:
        """Save knowledge anchored to code using the Memory Protocol.

        kind: decision | bugfix | gotcha | constraint | notebook_finding.
        Fill what (what was done), why (why it was needed), where (files/symbols),
        learned (the reusable lesson). topic_key (e.g. 'architecture/auth-model') groups an
        evolving subject: re-saving with the same key supersedes the previous version.
        Unsure of the key? call memory_ops(action='suggest_topic', query=title) first.
        """
        return svc.remember(
            kind=kind,
            title=title,
            body=body,
            targets=targets,
            scope=scope,
            supersedes_id=supersedes_id,
            topic_key=topic_key,
            what=what,
            why=why,
            where=where,
            learned=learned,
        )

    @mcp.tool()
    def session_summary(
        goal: str,
        discoveries: list[str] | None = None,
        completed: list[str] | None = None,
        next_steps: list[str] | None = None,
        files: list[str] | None = None,
    ) -> dict[str, Any]:
        """End-of-session handoff for the next session (or after context compaction).

        Call before finishing a long task or when the context is getting full.
        """
        return svc.session_summary(
            goal=goal,
            discoveries=discoveries,
            completed=completed,
            next_steps=next_steps,
            files=files,
        )

    @mcp.tool()
    def memory_ops(
        action: str,
        memory_id: str | None = None,
        other_id: str | None = None,
        verdict: str | None = None,
        query: str | None = None,
        topic_key: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Memory lifecycle & curation. action:
        history|confirm|supersede (memory_id) · topics · suggest_topic (query) ·
        compare (memory_id, other_id) · judge (memory_id=winner, other_id=loser,
        verdict=supersedes|duplicate|related|unrelated).
        """
        return svc.memory_ops(
            action=action,
            memory_id=memory_id,
            reason=reason,
            other_id=other_id,
            verdict=verdict,
            query=query,
            topic_key=topic_key,
        )

    return mcp


def run_mcp_server(repo_root: Path) -> None:
    """Start the FastMCP stdio server for `repo_root`."""
    mcp = create_mcp_server(repo_root)
    mcp.run()
