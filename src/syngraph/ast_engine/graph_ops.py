"""NetworkX graph analytics: communities, centrality, cycles, distances, and diagnostics."""

from __future__ import annotations

import itertools
from typing import Any

import networkx as nx

from syngraph.storage.db import SynGraphDB


def build_nx_graph(db: SynGraphDB, branch: str) -> nx.DiGraph:
    """Construct an in-memory NetworkX DiGraph for `branch` from `structure.db`."""
    graph = nx.DiGraph()
    for row in db.get_all_nodes(branch):
        graph.add_node(
            row["id"],
            name=row["name"],
            kind=row["kind"],
            file_path=row["file_path"],
            signature=row["signature"],
            start_line=row["start_line"],
            end_line=row["end_line"],
            community_id=row["community_id"],
        )
    for edge in db.get_all_edges(branch):
        graph.add_edge(
            edge["src_id"],
            edge["dst_id"],
            edge_type=edge["edge_type"],
            confidence=edge["confidence"],
            source=edge["source"],
        )
    return graph


def compute_and_store_metrics(db: SynGraphDB, branch: str) -> dict[str, int]:
    """Compute node degree scores and community IDs and persist them in `code_nodes`."""
    graph = build_nx_graph(db, branch)
    if graph.number_of_nodes() == 0:
        return {"nodes": 0, "communities": 0}

    undirected = graph.to_undirected()
    try:
        communities = nx.algorithms.community.louvain_communities(undirected, seed=42)
    except (nx.NetworkXError, ValueError):
        communities = list(nx.connected_components(undirected))

    node_community: dict[str, int] = {}
    for cid, members in enumerate(communities):
        for nid in members:
            node_community[nid] = cid

    for nid in graph.nodes:
        deg = int(graph.degree(nid))
        cid = node_community.get(nid, 0)
        db.struct_conn.execute(
            "UPDATE code_nodes SET degree_score = ?, community_id = ? WHERE id = ?",
            (deg, cid, nid),
        )
    db.commit_structure()
    return {"nodes": graph.number_of_nodes(), "communities": len(communities)}


def shortest_path(db: SynGraphDB, branch: str, src_id: str, dst_id: str) -> dict[str, Any]:
    """Find shortest directed path (falling back to undirected) with confidence bottleneck."""
    graph = build_nx_graph(db, branch)
    if src_id not in graph or dst_id not in graph:
        return {"found": False, "path": [], "confidence": None}

    try:
        nodes = nx.shortest_path(graph, src_id, dst_id)
        directed = True
    except nx.NetworkXNoPath:
        try:
            nodes = nx.shortest_path(graph.to_undirected(), src_id, dst_id)
            directed = False
        except nx.NetworkXNoPath:
            return {"found": False, "path": [], "confidence": None}

    hops: list[dict[str, str]] = []
    worst_conf = "EXTRACTED"
    for u, v in itertools.pairwise(nodes):
        data = graph.get_edge_data(u, v) or graph.get_edge_data(v, u) or {}
        conf = data.get("confidence", "INFERRED")
        if conf == "INFERRED":
            worst_conf = "INFERRED"
        hops.append(
            {
                "src": u,
                "dst": v,
                "edge_type": data.get("edge_type", "RELATED"),
                "confidence": conf,
            }
        )

    return {
        "found": True,
        "directed": directed,
        "nodes": nodes,
        "hops": hops,
        "confidence": worst_conf,
    }


def god_nodes(db: SynGraphDB, branch: str, limit: int = 10) -> list[dict[str, Any]]:
    rows = db.struct_conn.execute(
        """
        SELECT cn.id, cn.name, cn.kind, cn.degree_score, cn.community_id, f.path AS file_path
        FROM code_nodes cn
        JOIN files f ON f.id = cn.file_id
        WHERE cn.branch = ? AND cn.kind != 'file'
        ORDER BY cn.degree_score DESC, cn.name ASC
        LIMIT ?
        """,
        (branch, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def _find_scc_cycles(subg: nx.DiGraph, cycle_kind: str, max_cycles: int = 10) -> list[dict[str, Any]]:
    """Detect circular dependencies in O(V+E) using Tarjan SCCs and emit one shortest cycle per SCC."""
    cycles: list[dict[str, Any]] = []
    for scc in nx.strongly_connected_components(subg):
        if len(scc) <= 1:
            continue
        scc_nodes = sorted(scc)
        scc_sub = subg.subgraph(scc_nodes)
        start = scc_nodes[0]
        rep_cycle: list[str] = scc_nodes
        for nxt in scc_sub.successors(start):
            try:
                back = nx.shortest_path(scc_sub, nxt, start)
                rep_cycle = [start, *back]
                break
            except nx.NetworkXNoPath:
                continue
        cycles.append(
            {
                "kind": cycle_kind,
                "size": len(scc_nodes),
                "cycle": rep_cycle,
                "nodes": [
                    {
                        "id": nid,
                        "name": subg.nodes[nid].get("name"),
                        "file_path": subg.nodes[nid].get("file_path"),
                    }
                    for nid in rep_cycle
                ],
            }
        )
        if len(cycles) >= max_cycles:
            break
    return cycles


def _compute_distance_metrics(
    graph: nx.DiGraph,
    top_k: int,
) -> dict[str, Any]:
    """Compute average shortest path, diameter, and most distant pairs on the main component."""
    if graph.number_of_nodes() < 2 or graph.number_of_edges() == 0:
        return {
            "weak_components": nx.number_weakly_connected_components(graph) if graph.number_of_nodes() else 0,
            "avg_shortest_path": 0.0,
            "diameter": 0,
            "distant_pairs": [],
        }

    undirected = graph.to_undirected()
    components = sorted(nx.connected_components(undirected), key=len, reverse=True)
    largest = undirected.subgraph(components[0])
    n_comp = largest.number_of_nodes()

    if n_comp < 2:
        return {
            "weak_components": len(components),
            "avg_shortest_path": 0.0,
            "diameter": 0,
            "distant_pairs": [],
        }

    # Bound all-pairs shortest path computation for large repositories
    sample_nodes = sorted(largest.nodes) if n_comp <= 250 else sorted(largest.nodes)[:40]
    total_dist = 0
    pair_count = 0
    max_dist = 0
    distant_candidates: list[tuple[int, str, str]] = []

    for idx, src in enumerate(sample_nodes):
        lengths = nx.single_source_shortest_path_length(largest, src)
        for dst in sample_nodes[idx + 1 :]:
            d = lengths.get(dst)
            if d is None or d == 0:
                continue
            total_dist += d
            pair_count += 1
            max_dist = max(max_dist, d)
            if d >= 3:
                distant_candidates.append((d, src, dst))

    distant_candidates.sort(key=lambda item: item[0], reverse=True)
    distant_pairs = [
        {
            "distance": d,
            "src": {
                "id": u,
                "name": graph.nodes[u].get("name"),
                "file_path": graph.nodes[u].get("file_path"),
                "community_id": graph.nodes[u].get("community_id"),
            },
            "dst": {
                "id": v,
                "name": graph.nodes[v].get("name"),
                "file_path": graph.nodes[v].get("file_path"),
                "community_id": graph.nodes[v].get("community_id"),
            },
        }
        for d, u, v in distant_candidates[:top_k]
    ]

    return {
        "weak_components": len(components),
        "avg_shortest_path": round(total_dist / pair_count, 3) if pair_count else 0.0,
        "diameter": int(max_dist),
        "distant_pairs": distant_pairs,
    }


def analyze_graph_diagnostics(
    db: SynGraphDB,
    branch: str,
    *,
    top_k: int = 5,
    include_inferred_cycles: bool = False,
) -> dict[str, Any]:
    """Run structural diagnostics: cycles, betweenness, fan-in/out, distances, and memory hotspots."""
    graph = build_nx_graph(db, branch)
    if graph.number_of_nodes() == 0:
        return {
            "branch": branch,
            "summary": {
                "nodes": 0,
                "edges": 0,
                "weak_components": 0,
                "communities": 0,
                "avg_shortest_path": 0.0,
                "diameter": 0,
                "circular_dependencies": 0,
                "cross_community_ratio": 0.0,
            },
            "circular_dependencies": [],
            "chokepoints": [],
            "coupling_hubs": {"high_fan_in": [], "high_fan_out": []},
            "distances": {"weak_components": 0, "avg_shortest_path": 0.0, "diameter": 0, "distant_pairs": []},
            "cross_community_bridges": [],
            "risk_hotspots": [],
            "suggestions": [],
        }

    # 1. Circular dependencies (IMPORTS cycles + reliable EXTRACTED call/inherit cycles)
    import_edges = [
        (u, v)
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") == "IMPORTS"
    ]
    import_sub = graph.edge_subgraph(import_edges).copy()

    call_edges = [
        (u, v)
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") in ("CALLS", "INHERITS", "IMPLEMENTS", "REFERENCES")
        and (include_inferred_cycles or d.get("confidence") == "EXTRACTED")
    ]
    call_sub = graph.edge_subgraph(call_edges).copy()

    circular_deps = _find_scc_cycles(import_sub, "import_cycle", max_cycles=top_k) + _find_scc_cycles(
        call_sub, "dependency_cycle", max_cycles=top_k
    )

    # 2. Centrality on symbol-level subgraph (or full graph if no symbol edges exist)
    symbol_nodes = [n for n, d in graph.nodes(data=True) if d.get("kind") not in ("file", "doc_section")]
    metric_graph = graph.subgraph(symbol_nodes).copy() if len(symbol_nodes) >= 2 else graph
    if metric_graph.number_of_edges() == 0 and graph.number_of_edges() > 0:
        metric_graph = graph

    n_metric = metric_graph.number_of_nodes()
    k_sample = None if n_metric <= 400 else min(100, n_metric)
    bw_scores: dict[str, float] = (
        nx.betweenness_centrality(metric_graph, k=k_sample, seed=42)
        if n_metric > 1
        else dict.fromkeys(metric_graph.nodes, 0.0)
    )
    cl_scores: dict[str, float] = (
        nx.closeness_centrality(metric_graph)
        if n_metric > 1
        else dict.fromkeys(metric_graph.nodes, 0.0)
    )

    def _entry(nid: str) -> dict[str, Any]:
        ndata = metric_graph.nodes[nid]
        return {
            "id": nid,
            "name": ndata.get("name"),
            "kind": ndata.get("kind"),
            "file_path": ndata.get("file_path"),
            "community_id": ndata.get("community_id"),
            "in_degree": int(metric_graph.in_degree(nid)),
            "out_degree": int(metric_graph.out_degree(nid)),
            "betweenness": round(float(bw_scores.get(nid, 0.0)), 4),
            "closeness": round(float(cl_scores.get(nid, 0.0)), 4),
        }

    chokepoints = [
        _entry(nid)
        for nid, score in sorted(bw_scores.items(), key=lambda kv: kv[1], reverse=True)
        if score > 0.0
    ][:top_k]

    high_fan_in = [
        _entry(nid)
        for nid in sorted(metric_graph.nodes, key=lambda n: metric_graph.in_degree(n), reverse=True)
        if metric_graph.in_degree(nid) > 0
    ][:top_k]

    high_fan_out = [
        _entry(nid)
        for nid in sorted(metric_graph.nodes, key=lambda n: metric_graph.out_degree(n), reverse=True)
        if metric_graph.out_degree(nid) > 0
    ][:top_k]

    # 3. Distances & diameter
    dist_metrics = _compute_distance_metrics(metric_graph, top_k=top_k)

    # 4. Community boundaries & cross-community edges
    community_ids = {
        d.get("community_id") for _, d in graph.nodes(data=True) if d.get("community_id") is not None
    }
    cross_edges: list[dict[str, Any]] = []
    for u, v, d in graph.edges(data=True):
        cu = graph.nodes[u].get("community_id")
        cv = graph.nodes[v].get("community_id")
        if cu is not None and cv is not None and cu != cv:
            cross_edges.append(
                {
                    "src_id": u,
                    "src_name": graph.nodes[u].get("name"),
                    "src_community": cu,
                    "dst_id": v,
                    "dst_name": graph.nodes[v].get("name"),
                    "dst_community": cv,
                    "edge_type": d.get("edge_type"),
                    "confidence": d.get("confidence"),
                }
            )
    total_edges = graph.number_of_edges()
    cross_ratio = round(len(cross_edges) / total_edges, 3) if total_edges else 0.0

    # 5. Cross-reference central / cyclic nodes against memory.db (risk hotspots)
    db.ensure_attached()
    candidate_ids = {item["id"] for item in chokepoints + high_fan_in}
    for cyc in circular_deps:
        candidate_ids.update(cyc["cycle"])

    risk_hotspots: list[dict[str, Any]] = []
    if candidate_ids:
        placeholders = ",".join("?" for _ in candidate_ids)
        rows = db.struct_conn.execute(
            f"""
            SELECT ml.target_id, m.id AS memory_id, m.kind, m.status, m.title
            FROM mem.memory_links ml
            JOIN mem.memories m ON m.id = ml.memory_id
            WHERE ml.target_id IN ({placeholders})
              AND (m.status IN ('stale', 'needs_review') OR m.kind = 'bugfix')
            ORDER BY m.created_at DESC
            """,
            sorted(candidate_ids),
        ).fetchall()
        for r in rows[:top_k]:
            tid = r["target_id"]
            risk_hotspots.append(
                {
                    "node_id": tid,
                    "node_name": graph.nodes[tid].get("name") if tid in graph else tid,
                    "betweenness": round(float(bw_scores.get(tid, 0.0)), 4),
                    "in_degree": int(metric_graph.in_degree(tid)) if tid in metric_graph else 0,
                    "memory_id": r["memory_id"],
                    "memory_kind": r["kind"],
                    "memory_status": r["status"],
                    "memory_title": r["title"],
                }
            )

    # 6. Actionable suggestions for AI agents & engineers
    suggestions: list[dict[str, Any]] = []
    for cyc in circular_deps:
        names = " -> ".join(str(n["name"]) for n in cyc["nodes"])
        suggestions.append(
            {
                "severity": "high",
                "category": cyc["kind"],
                "targets": cyc["cycle"],
                "message": f"Circular dependency detected ({cyc['kind']}): {names}.",
                "suggested_action": "Extract shared types/interfaces into a lower-level module to break the cycle.",
            }
        )
    for cp in chokepoints[:2]:
        if cp["betweenness"] >= 0.15:
            suggestions.append(
                {
                    "severity": "medium",
                    "category": "high_betweenness_chokepoint",
                    "targets": [cp["id"]],
                    "message": (
                        f"`{cp['name']}` ({cp['file_path']}) is a structural bridge "
                        f"(betweenness={cp['betweenness']}, in={cp['in_degree']}, out={cp['out_degree']})."
                    ),
                    "suggested_action": "Keep its signature stable, ensure unit tests cover it, and record contract rules with `remember`.",
                }
            )
    for hub in high_fan_out[:2]:
        if hub["out_degree"] >= 6:
            suggestions.append(
                {
                    "severity": "medium",
                    "category": "high_fan_out",
                    "targets": [hub["id"]],
                    "message": f"`{hub['name']}` calls/depends on {hub['out_degree']} targets (high fan-out).",
                    "suggested_action": "Consider splitting orchestration responsibilities into smaller single-purpose functions.",
                }
            )
    for hs in risk_hotspots[:3]:
        suggestions.append(
            {
                "severity": "high" if hs["memory_status"] == "stale" else "medium",
                "category": "structural_memory_hotspot",
                "targets": [hs["node_id"], hs["memory_id"]],
                "message": (
                    f"Central symbol `{hs['node_name']}` (in_degree={hs['in_degree']}, "
                    f"betweenness={hs['betweenness']}) has {hs['memory_status']} {hs['memory_kind']} memory: {hs['memory_title']}."
                ),
                "suggested_action": "Inspect current code and call `memory_ops(action='confirm'|'supersede')` before refactoring.",
            }
        )

    return {
        "branch": branch,
        "summary": {
            "nodes": graph.number_of_nodes(),
            "edges": total_edges,
            "weak_components": dist_metrics["weak_components"],
            "communities": len(community_ids),
            "avg_shortest_path": dist_metrics["avg_shortest_path"],
            "diameter": dist_metrics["diameter"],
            "circular_dependencies": len(circular_deps),
            "cross_community_ratio": cross_ratio,
        },
        "circular_dependencies": circular_deps,
        "chokepoints": chokepoints,
        "coupling_hubs": {
            "high_fan_in": high_fan_in,
            "high_fan_out": high_fan_out,
        },
        "distances": dist_metrics,
        "cross_community_bridges": cross_edges[:top_k],
        "risk_hotspots": risk_hotspots,
        "suggestions": suggestions,
    }


def node_centrality_profile(graph: nx.DiGraph, node_id: str) -> dict[str, Any]:
    """Compute lightweight in/out degree and betweenness for a single inspected node."""
    if node_id not in graph:
        return {"in_degree": 0, "out_degree": 0, "betweenness": 0.0}
    n = graph.number_of_nodes()
    k_sample = None if n <= 250 else min(80, n)
    bw = nx.betweenness_centrality(graph, k=k_sample, seed=42) if n > 1 else {node_id: 0.0}
    return {
        "in_degree": int(graph.in_degree(node_id)),
        "out_degree": int(graph.out_degree(node_id)),
        "betweenness": round(float(bw.get(node_id, 0.0)), 4),
    }
