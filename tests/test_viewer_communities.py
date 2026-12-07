"""Symbols without a community (interrupted index) must not collapse into one cluster."""

from __future__ import annotations

from pathlib import Path

from cognoia.viewer import server
from cognoia.viewer.server import _svg_cluster_key


def _node(nid: str, path: str, community: int | None) -> dict:
    return {"id": nid, "name": nid, "kind": "function", "file_path": path, "community_id": community}


def test_nodes_without_community_cluster_by_folder() -> None:
    a1, a2 = _node("a1", "pkg/a/x.py", None), _node("a2", "pkg/a/y.py", None)
    b1 = _node("b1", "pkg/b/z.py", None)
    c0, c7 = _node("c0", "pkg/a/w.py", 0), _node("c7", "pkg/c/v.py", 7)

    assert _svg_cluster_key(a1) == _svg_cluster_key(a2)
    assert _svg_cluster_key(a1) != _svg_cluster_key(b1)
    # never merged with community 0, even in the same folder
    assert _svg_cluster_key(a1) != _svg_cluster_key(c0)
    assert _svg_cluster_key(c0) != _svg_cluster_key(c7)


def test_svg_renders_with_missing_communities(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    nodes = [_node("a1", "pkg/a/x.py", None), _node("b1", "pkg/b/z.py", None), _node("c0", "pkg/c/w.py", 0)]
    payload = {"branch": "main", "nodes": nodes, "edges": [], "memories": [], "memory_edges": []}
    monkeypatch.setattr(server, "build_viewer_payload", lambda _root: payload)
    svg = server.render_graph_svg(tmp_path)
    assert svg.count('<circle cx=') == 3
