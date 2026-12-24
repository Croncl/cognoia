"""Pure-Python service behind the Cognoia MCP tools: one method per tool, lean answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cognoia.agents.claude_hooks import _working_tree_snapshot
from cognoia.ast_engine.architecture import architecture_summary, build_architecture
from cognoia.ast_engine.data_view import build_data_view, data_summary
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
from cognoia.health import run_health_check
from cognoia.memory_engine.anchors import anchor_links
from cognoia.memory_engine.embeddings import EmbedderProtocol, get_embedder
from cognoia.memory_engine.lifecycle import (
    get_history,
    memory_author,
    revalidate_memory,
    store_memory,
    store_session_summary,
    supersede_memory,
)
from cognoia.memory_engine.protocol import (
    SESSION_KIND,
    build_protocol_body,
    compare_memories,
    judge_memories,
    memory_summary,
    protocol_gaps,
    suggest_topic_key,
)
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.memory_engine.safety import WITHHELD, SecretDetectedError, load_trust
from cognoia.storage.db import CognoiaDB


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
PENDING_NOTE = (
    "Files in `pending` were edited but are not in the graph yet (an index is running): "
    "symbols in them may be missing from this answer; read them directly if needed."
)
PENDING_MAX = 10


def _pending(stale: list[str] | None, shown: set[str]) -> dict[str, Any]:
    """Edited files the refresh deferred and the answer does not show: a MISS must not look final."""
    rest = sorted(set(stale or []) - shown)
    return {"pending": rest[:PENDING_MAX], "note": PENDING_NOTE} if rest else {}


# Lean answers (ADR-037): ids without the branch prefix, "start-end" line ranges, no nulls,
# no internal fields (match_reason, entity_type), one-line summaries. `inspect_context` is
# the on-demand layer with memory bodies; both answers are capped by a token budget.
SUMMARY_CHARS = 120
SIGNATURE_CHARS = 200
MIN_TOOL_BUDGET = 150


def _tokens(obj: Any) -> int:
    return max(1, (len(json.dumps(obj, ensure_ascii=False)) + 3) // 4)


def _short_id(entity_id: str, branch: str) -> str:
    prefix = f"{branch}:"
    return entity_id.removeprefix(prefix)


def _lines(start: int | None, end: int | None) -> str | None:
    if start is None:
        return None
    return f"{start}-{end}" if end is not None and end != start else str(start)


def _span_key(node_id: str) -> str:
    """A PDF node's line numbers are page numbers (ADR-044)."""
    return "pages" if node_id.split("::", 1)[0].lower().endswith(".pdf") else "lines"


def _one_line(text: str | None, limit: int = SUMMARY_CHARS) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _memory_line(db: CognoiaDB, hit: Any) -> str:
    """Memory summary cut to SUMMARY_CHARS keeping the Rejected option (see memory_summary)."""
    mem = db.get_memory(hit.entity_id)
    return memory_summary(mem.body, SUMMARY_CHARS) if mem else _one_line(hit.summary)


def _compact_code(entry: dict[str, Any], branch: str) -> dict[str, Any]:
    """`{id, lines, sig?, title?, stale?}`; title only when the id does not already say it."""
    sid = _short_id(entry["id"], branch)
    out: dict[str, Any] = {"id": sid}
    if (lines := _lines(entry.get("start_line"), entry.get("end_line"))) is not None:
        out[_span_key(sid)] = lines
    name = sid.rsplit("::", 1)[-1]
    title = entry.get("title") or ""
    if title and name not in ("<file>",) and title != name and not name.endswith(f".{title}"):
        out["title"] = _one_line(title)
    sig = entry.get("sig") or ""
    if sig and sig != title and sig != entry.get("file_path"):
        out["sig"] = _one_line(sig, SIGNATURE_CHARS)
    if entry.get("stale"):
        out["stale"] = True
    return out


def _budget(requested: int | None, default: int) -> int:
    return max(MIN_TOOL_BUDGET, int(requested or default))


class CognoiaToolService:
    """Implements the 6 consolidated Cognoia agent tools over `structure.db` and `memory.db`."""

    def __init__(
        self,
        repo_root: Path,
        *,
        embedder: EmbedderProtocol | None = None,
        hub_degree_threshold: int = 12,
        refresh: bool = True,
        state_root: Path | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve()
        # an ingested source is a snapshot (updated by `cognoia sources update`), not a tree
        # being edited, and the session state belongs to the project that asked (ADR-054)
        self.refresh_on_query = refresh
        self.state_root = (state_root or repo_root).resolve()
        self.cfg = load_config(self.repo_root)
        self.embedder = embedder if embedder is not None else get_embedder(self.cfg)
        self.hub_degree_threshold = hub_degree_threshold

    def _open_db(self) -> CognoiaDB:
        return CognoiaDB(self.repo_root, config=self.cfg, enable_vec=self.cfg.vec_enabled)

    def _refresh(self, db: CognoiaDB, branch: str) -> RefreshResult:
        """Bring uncommitted edits into the graph before answering (no embeddings)."""
        if not self.refresh_on_query:
            return RefreshResult()
        return refresh_working_tree(self.repo_root, db, branch, self.cfg)

    def _resolve_target_nodes(
        self, db: CognoiaDB, branch: str, target: str
    ) -> list[dict[str, Any]]:
        exact = db.get_node(target)
        if exact is None and "::" in target:  # short id from a lean answer (no branch prefix)
            exact = db.get_node(f"{branch}:{target}")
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

    @staticmethod
    def _memory_detail(db: CognoiaDB, m: Any) -> dict[str, Any]:
        """Full memory for `inspect_context(<memory id>)`: query_brain only gives one line."""
        verified = load_trust(db).is_trusted(m)
        out: dict[str, Any] = {
            "memory": {
                "id": m.id,
                "kind": m.kind,
                "title": m.title,
                "body": m.body if verified else WITHHELD,
                "status": m.status,
                "topic_key": m.topic_key,
                "targets": [link["target_id"] for link in m.links],
            }
        }
        if m.author:
            out["memory"]["author"] = m.author
        if verified:
            db.record_memory_events([m.id], "surfaced", "inspect_context")
        else:
            out["memory"]["verified"] = False
        return out

    def inspect_context(
        self, target: str, depth: int = 1, token_budget: int | None = None
    ) -> dict[str, Any]:
        """Inspect a symbol or file: signature, line range, filtered neighbors, and memories.

        Lean answer (ADR-037): `target` {id, kind, sig, lines}, `also` (other matches),
        `neighbors` grouped by file as "->CALLS name 12-30" (-> outgoing, <- incoming),
        anchored `memories` with their bodies. Over `token_budget` (default
        `token_budget_tool`), neighbors are dropped from the end, then memory bodies are cut.
        """
        _mark_graph_queried(self.state_root)
        git_ctx = get_git_context(self.repo_root)
        depth = max(1, min(depth, 3))

        with self._open_db() as db:
            memory = db.get_memory(target.strip())
            if memory is not None:  # a memory id from query_brain: give its full body
                return self._memory_detail(db, memory)
            refresh = self._refresh(db, git_ctx.branch)
            nodes = self._resolve_target_nodes(db, git_ctx.branch, target)
            if not nodes:
                return {"found": False, "target": target, "branch": git_ctx.branch, **_pending(refresh.stale, set())}

            graph = build_nx_graph(db, git_ctx.branch)
            primary = nodes[0]
            primary_id = primary["id"]

            # BFS neighbors up to `depth`. A hub (degree >= hub_degree_threshold) is listed when it
            # is a direct neighbor, since a real caller can be heavily used itself (a CLI command
            # or MCP tool called from many tests), but the walk never goes through it, and hubs
            # further away are dropped: they would flood the list with unrelated symbols.
            neighbors: list[dict[str, Any]] = []
            visited = {primary_id}
            frontier = [primary_id]
            for level in range(depth):
                next_frontier: list[str] = []
                for nid in frontier:
                    if nid not in graph:
                        continue
                    for nbr in list(graph.successors(nid)) + list(graph.predecessors(nid)):
                        if nbr in visited:
                            continue
                        visited.add(nbr)
                        is_hub = graph.degree(nbr) >= self.hub_degree_threshold
                        if is_hub and level > 0:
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
                        if not is_hub:
                            next_frontier.append(nbr)
                frontier = next_frontier

            # Collect memories anchored to target or its file
            active_memories: list[dict[str, Any]] = []
            staleness_alerts: list[dict[str, Any]] = []
            seen_mems: set[str] = set()
            lookup_ids = [n["id"] for n in nodes] + [
                f"{git_ctx.branch}:{primary['file_path']}::<file>",
                primary["file_path"],  # `module` memories are anchored by path (ADR-089)
            ]
            trust = load_trust(db)
            for tid in dict.fromkeys(lookup_ids):
                for m in db.get_memories_for_target(tid):
                    if m["id"] in seen_mems or m["kind"] == SESSION_KIND:
                        continue  # a handoff lists the files it touched; it is not about them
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
            branch = git_ctx.branch
            stale = set(refresh.stale or [])
            central = node_centrality_profile(graph, primary_id)
            head = {
                "id": _short_id(primary_id, branch),
                "kind": primary["kind"],
                **({"sig": _one_line(primary["signature"], SIGNATURE_CHARS)} if primary.get("signature") else {}),
                **({_span_key(primary_id): ln} if (ln := _lines(primary["start_line"], primary["end_line"])) else {}),
                **({"stale": True} if primary.get("file_path") in stale else {}),
            }
            also = [
                f"{_short_id(n['id'], branch)} {_lines(n['start_line'], n['end_line']) or ''}".strip()
                for n in nodes[1:5]
            ]
            nbr_items: list[tuple[str, str]] = []
            for nb in neighbors[:15]:
                arrow = "->" if nb["direction"] == "outgoing" else "<-"
                name = _short_id(nb["id"], branch).rsplit("::", 1)[-1]
                fp = nb.get("file_path") or "?"
                text = f"{arrow}{nb.get('edge_type') or 'REL'} {name} {_lines(nb.get('start_line'), nb.get('end_line')) or ''}"
                nbr_items.append((fp + (" (stale)" if fp in stale else ""), text.strip()))

            def _mem(e: dict[str, Any], with_status: bool) -> dict[str, Any]:
                out = {"id": e["id"], "kind": e["kind"], "title": e["title"], "body": e["body"]}
                if with_status:
                    out["status"] = e["status"]
                if not e["verified"]:
                    out["verified"] = False
                return out

            # "Nobody calls it" and "could not tell" look the same in a list of callers (ADR-091)
            unseen = ""
            if primary["kind"] in ("function", "method"):
                files = db.unlinked_callers(branch, [primary["name"]]).get(primary["name"], [])
                if files:
                    shown = ", ".join(f for f, _ in files[:3]) + (f" +{len(files) - 3}" if len(files) > 3 else "")
                    unseen = (
                        f"{sum(n for _, n in files)} functions call .{primary['name']}() on an object of "
                        f"unknown type, maybe this one: {shown}"
                    )
            budget = _budget(token_budget, self.cfg.token_budget_tool)
            # A document chunk answers with its own text: the agent gets the relevant part of
            # a manual or PDF here, without reading the file (PDF pages cannot be read by line).
            doc_text = ""
            if primary["kind"] == "doc_section":
                doc_text = db.node_content(primary_id).split("\n", 1)[-1].strip()

            def _build(n_nbrs: int, body_chars: int | None) -> dict[str, Any]:
                grouped: dict[str, list[str]] = {}
                for fp, text in nbr_items[:n_nbrs]:
                    grouped.setdefault(fp, []).append(text)
                mems = [_mem(e, False) for e in active_memories] + [_mem(e, True) for e in staleness_alerts]
                if body_chars is not None:
                    for m in mems:
                        if len(m["body"]) > body_chars:
                            m["body"] = m["body"][:body_chars].rstrip() + "… (cut by token_budget)"
                res: dict[str, Any] = {"found": True, "branch": branch, "target": head}
                if doc_text:
                    res["text"] = doc_text
                if also:
                    res["also"] = also
                res["centrality"] = {"in": central["in_degree"], "out": central["out_degree"], "bw": central["betweenness"]}
                if grouped:
                    res["neighbors"] = grouped
                if unseen:
                    res["unlinked_calls"] = unseen
                if mems:
                    res["memories"] = mems
                if n_nbrs < len(nbr_items):
                    res["omitted"] = (
                        f"{len(nbr_items) - n_nbrs} neighbors over token_budget={budget}; "
                        "pass a larger token_budget to see them"
                    )
                elif len(neighbors) > len(nbr_items):
                    res["omitted"] = (
                        f"{len(neighbors) - len(nbr_items)} more neighbors past the first "
                        f"{len(nbr_items)}; trace_path or graph_overview(mode='module') show the rest"
                    )
                return res

            n_nbrs = len(nbr_items)
            result = _build(n_nbrs, None)
            while _tokens(result) > budget and n_nbrs > 0:
                n_nbrs -= 1
                result = _build(n_nbrs, None)
            if _tokens(result) > budget:
                result = _build(0, 300)
            if doc_text and (over := _tokens(result) - budget) > 0:
                keep = max(200, len(doc_text) - over * 4)
                doc_text = doc_text[:keep].rstrip() + "… (cut by token_budget)"
                result = _build(0, 300)
            if primary.get("file_path") in stale or any(nb.get("file_path") in stale for nb in neighbors[:15]):
                result["note"] = STALE_NOTE
            payload_tokens = _tokens(result)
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
        token_budget: int | None = None,
    ) -> dict[str, Any]:
        """Hybrid search returning compact titles/summaries and line ranges (no full files).

        Lean answer (ADR-037), first layer of progressive disclosure: code hits are
        {id, lines, sig}, memory hits {id, memory: title, summary} with one-line summaries;
        bodies come from `inspect_context`. Hits over `token_budget` are dropped from the end.
        """
        _mark_graph_queried(self.state_root)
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
            stale = set(refresh.stale or [])
            hits: list[dict[str, Any]] = []
            for h in res.hits:
                if h.entity_type == "memory":
                    unverified = h.entity_id in unverified_ids
                    mem: dict[str, Any] = {
                        "id": h.entity_id,
                        "memory": _one_line(h.title),
                        "summary": WITHHELD if unverified else _memory_line(db, h),
                    }
                    if unverified:
                        mem["verified"] = False
                    if h.status and h.status != "active":
                        mem["status"] = h.status
                    hits.append(mem)
                else:
                    hits.append(
                        _compact_code(
                            {
                                "id": h.entity_id,
                                "title": h.title,
                                "sig": h.summary,
                                "file_path": h.file_path,
                                "start_line": h.start_line,
                                "end_line": h.end_line,
                                "stale": h.file_path in stale,
                            },
                            git_ctx.branch,
                        )
                    )
            result: dict[str, Any] = {"confidence": res.confidence, "branch": git_ctx.branch, "hits": hits}
            budget = _budget(token_budget, self.cfg.token_budget_tool)
            dropped = 0
            while _tokens(result) > budget and len(result["hits"]) > 1:
                result["hits"].pop()
                dropped += 1
            if dropped:
                result["omitted"] = f"{dropped} hits over token_budget={budget}"
            notes = [STALE_NOTE] if any(h.get("stale") for h in result["hits"]) else []
            shown = {h.file_path for h in res.hits if h.file_path}
            if pending := _pending(refresh.stale, shown):
                result["pending"] = pending["pending"]
                notes.append(PENDING_NOTE)
            if notes:
                result["note"] = " ".join(notes)
            payload_tokens = _tokens(result)
            hit_files = [h.file_path for h in res.hits if h.file_path]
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
        _mark_graph_queried(self.state_root)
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
        """Inspect `hubs`, `clusters`, `stats`, `diagnostics`, `architecture`, `data`, `impact` or `tour` for the current branch."""
        git_ctx = get_git_context(self.repo_root)
        if mode == "health":
            return {"mode": "health", **run_health_check(self.repo_root)}
        if mode in ("module", "modules"):
            mode = "architecture"
        with self._open_db() as db:
            if mode == "architecture":
                arch = build_architecture(db, git_ctx.branch, self.repo_root)
                result: dict[str, Any] = {"mode": "architecture", **architecture_summary(arch)}
            elif mode == "data":
                view = build_data_view(db, git_ctx.branch, self.repo_root)
                result = {"mode": "data", **data_summary(view)}
            elif mode == "tour":
                from cognoia.ast_engine.tour import build_tour

                full_tour = build_tour(db, git_ctx.branch, self.repo_root)
                keep = ("step", "name", "kind", "file_path", "start_line", "why", "reason", "file_summary")
                result = {
                    "mode": "tour",
                    "branch": git_ctx.branch,
                    "steps": [{k: s[k] for k in keep if s.get(k)} for s in full_tour["steps"]],
                }
            elif mode == "impact":
                from cognoia.ast_engine.impact import diff_impact

                full = diff_impact(db, git_ctx.branch, self.repo_root)

                def _brief(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
                    keep = ("name", "kind", "file_path", "start_line", "depth", "edge_type", "test")
                    return [{k: r[k] for k in keep if k in r} for r in rows[:60]]

                result = {"mode": "impact", **full}
                if full.get("available"):
                    result["changed"] = _brief([r for r in full["changed"] if r["kind"] != "file"])
                    result["impacted"] = _brief(full["impacted"])
                    result["no_test"] = _brief(full["no_test"])
            elif mode == "diagnostics":
                result = {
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
        rejected: str | None = None,
        author: str | None = None,
    ) -> dict[str, Any]:
        """Persist a memory following the Memory Protocol (What / Why / Where / Learned)."""
        if any((what, why, where, learned, rejected)):
            structured = build_protocol_body(what, why, where, learned, rejected)
            body = f"{structured}\n\n{body.strip()}" if body.strip() else structured
        if not body.strip():
            return {"error": "Provide `body` or the protocol fields what/why/where/learned."}

        git_ctx = get_git_context(self.repo_root)
        with self._open_db() as db:
            self._refresh(db, git_ctx.branch)  # anchors may be symbols created minutes ago
            links, unknown = anchor_links(db, git_ctx.branch, targets or [], scope=scope)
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
                    author=author or memory_author(),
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
            cited = [link["target_id"].removeprefix(f"{git_ctx.branch}:") for link in links if link.get("cite")]
            if cited:  # `path:line` targets: the symbols those lines turned out to be in
                result["cited_in"] = cited
            warnings: list[str] = []
            gaps = protocol_gaps(body, kind)
            if gaps:
                warnings.append(f"Memory Protocol: missing {', '.join(gaps)}.")
            if unknown:
                warnings.append(f"Anchors not found in the current graph (will never go stale): {unknown}")
            if stored is None or not stored.topic_key:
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
                            **({"author": m.author} if m.author else {}),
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
