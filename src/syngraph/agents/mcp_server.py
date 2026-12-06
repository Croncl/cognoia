"""Consolidated 6-tool FastMCP server and pure-Python service layer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from syngraph.ast_engine.graph_ops import (
    analyze_graph_diagnostics,
    build_nx_graph,
    god_nodes,
    node_centrality_profile,
    shortest_path,
)
from syngraph.config import load_config, syngraph_dir
from syngraph.git_bridge.diff import get_git_context
from syngraph.memory_engine.embeddings import EmbedderProtocol, get_embedder
from syngraph.memory_engine.lifecycle import (
    get_history,
    revalidate_memory,
    store_memory,
    supersede_memory,
)
from syngraph.memory_engine.retriever import HybridRetriever
from syngraph.storage.db import SynGraphDB


def _mark_graph_queried(repo_root: Path) -> None:
    state_path = syngraph_dir(repo_root) / "session_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    data["graph_queried"] = True
    state_path.write_text(json.dumps(data), encoding="utf-8")


class SynGraphToolService:
    """Implements the 6 consolidated SynGraph agent tools over `structure.db` and `memory.db`."""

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

    def _open_db(self) -> SynGraphDB:
        return SynGraphDB(self.repo_root, config=self.cfg, enable_vec=self.cfg.vec_enabled)

    def _resolve_target_nodes(
        self, db: SynGraphDB, branch: str, target: str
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
            for tid in dict.fromkeys(lookup_ids):
                for m in db.get_memories_for_target(tid):
                    if m["id"] in seen_mems:
                        continue
                    seen_mems.add(m["id"])
                    entry = {
                        "id": m["id"],
                        "kind": m["kind"],
                        "title": m["title"],
                        "body": m["body"],
                        "status": m["status"],
                        "relation": m["relation"],
                    }
                    if m["status"] == "active":
                        active_memories.append(entry)
                    else:
                        staleness_alerts.append(entry)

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
            retriever = HybridRetriever(db, embedder=self.embedder)
            res = retriever.search(
                question,
                branch=git_ctx.branch,
                scope=scope,
                limit=limit,
            )
            result = {
                "confidence": res.confidence,
                "branch": git_ctx.branch,
                "hits": [
                    {
                        "entity_type": h.entity_type,
                        "entity_id": h.entity_id,
                        "title": h.title,
                        "summary": h.summary,
                        "file_path": h.file_path,
                        "start_line": h.start_line,
                        "end_line": h.end_line,
                        "status": h.status,
                        "match_reason": h.match_reason,
                    }
                    for h in res.hits
                ],
            }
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
        body: str,
        targets: list[str] | None = None,
        scope: str = "symbol",
        supersedes_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a decision, bugfix, gotcha, or constraint anchored to current git state."""
        git_ctx = get_git_context(self.repo_root)
        target_kind = "file" if scope == "module" else "node"
        links = [
            {"target_id": t, "target_kind": target_kind, "relation": "ABOUT"}
            for t in (targets or [])
        ]
        with self._open_db() as db:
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
            )
            return {"memory_id": mem_id, "branch": git_ctx.branch, "commit_sha": git_ctx.head_sha}

    def memory_ops(
        self,
        action: str,
        memory_id: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Inspect memory `history`, `confirm` a stale memory, or `supersede` it."""
        with self._open_db() as db:
            if action == "history":
                chain = get_history(db, memory_id)
                return {
                    "action": "history",
                    "memory_id": memory_id,
                    "versions": [
                        {
                            "id": m.id,
                            "version": m.version,
                            "status": m.status,
                            "title": m.title,
                            "body": m.body,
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
    """Build a FastMCP server exposing the 6 consolidated SynGraph tools."""
    from fastmcp import FastMCP  # type: ignore[import-not-found]

    mcp = FastMCP("syngraph")
    svc = SynGraphToolService(repo_root)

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
        """Return structural overview: mode='hubs' | 'clusters' | 'stats' | 'diagnostics'."""
        return svc.graph_overview(mode=mode)

    @mcp.tool()
    def remember(
        kind: str,
        title: str,
        body: str,
        targets: list[str] | None = None,
        scope: str = "symbol",
        supersedes_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a versioned decision, bugfix, gotcha, or constraint anchored to code."""
        return svc.remember(
            kind=kind,
            title=title,
            body=body,
            targets=targets,
            scope=scope,
            supersedes_id=supersedes_id,
        )

    @mcp.tool()
    def memory_ops(action: str, memory_id: str, reason: str | None = None) -> dict[str, Any]:
        """Manage memory lifecycle: action='history' | 'confirm' | 'supersede'."""
        return svc.memory_ops(action=action, memory_id=memory_id, reason=reason)

    return mcp


def run_mcp_server(repo_root: Path) -> None:
    """Start the FastMCP stdio server for `repo_root`."""
    mcp = create_mcp_server(repo_root)
    mcp.run()
