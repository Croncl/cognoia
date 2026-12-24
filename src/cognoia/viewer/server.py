"""Lightweight local HTTP server, interactive canvas graph UI, and SVG/HTML exporter."""

from __future__ import annotations

import html
import json
import math
import sys
import threading
import time
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from cognoia.ast_engine.architecture import build_architecture, edge_links
from cognoia.ast_engine.data_view import build_data_view
from cognoia.ast_engine.graph_ops import analyze_graph_diagnostics
from cognoia.config import memory_db_path, structure_db_path
from cognoia.git_bridge.diff import get_git_context
from cognoia.memory_engine.protocol import SESSION_KIND
from cognoia.storage.db import CognoiaDB

_STATIC_DIR = Path(__file__).parent / "static"


def _json_for_script(value: Any) -> str:
    """Serialize JSON safely for inlining inside a <script> tag."""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _render_html(
    embedded_data: dict[str, Any] | None = None,
    embedded_diag: dict[str, Any] | None = None,
    embedded_arch: dict[str, Any] | None = None,
    embedded_dataview: dict[str, Any] | None = None,
) -> str:
    """Assemble the single-page viewer (HTML + inlined CSS/JS, optionally with embedded data)."""
    page = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (_STATIC_DIR / "viewer.css").read_text(encoding="utf-8")
    js = "\n".join(
        (_STATIC_DIR / name).read_text(encoding="utf-8") for name in ("viewer.js", "arch.js", "data.js", "quests.js")
    )
    if embedded_data is not None:
        js = js.replace("/*__DATA__*/null", _json_for_script(embedded_data), 1)
    if embedded_diag is not None:
        js = js.replace("/*__DIAG__*/null", _json_for_script(embedded_diag), 1)
    if embedded_arch is not None:
        js = js.replace("/*__ARCH__*/null", _json_for_script(embedded_arch), 1)
    if embedded_dataview is not None:
        js = js.replace("/*__DATAVIEW__*/null", _json_for_script(embedded_dataview), 1)
    return page.replace("/*__CSS__*/", css, 1).replace("/*__JS__*/", js, 1)


# A browser cannot lay out (or even download) a whole large repo: hermes-agent has
# 324k symbols, a 180 MB payload. Above this many symbols the viewer shows a subset.
VIEWER_MAX_SYMBOLS = 3000
VIEWER_EDGES_PER_SYMBOL = 7  # 21k edges at the default; more is an unreadable hairball
# Past this many symbols even loading the whole graph to pick 3,000 costs gigabytes (the Linux
# kernel has ~1M): the graph tab then needs a folder, chosen on the map (ADR-055).
VIEWER_SCOPE_SYMBOLS = 50_000


def _limit_graph(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    anchored: set[str],
    max_symbols: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int] | None]:
    """Keep the symbols that matter most: memory-anchored first, then the most connected."""
    symbols = [n for n in nodes if n["kind"] != "file"]
    if len(symbols) <= max_symbols:
        return nodes, edges, None
    symbols.sort(key=lambda n: (n["id"] not in anchored, -(n.get("degree_score") or 0.0), n["id"]))
    keep = {n["id"] for n in symbols[:max_symbols]}
    kept_files = {n["file_path"] for n in symbols[:max_symbols]}
    kept_nodes = [
        n for n in nodes if n["id"] in keep or (n["kind"] == "file" and n["file_path"] in kept_files)
    ]
    ids = {n["id"] for n in kept_nodes}
    kept_edges = [e for e in edges if e["src_id"] in ids and e["dst_id"] in ids]
    total_edges = len(kept_edges)
    if total_edges > max_symbols * VIEWER_EDGES_PER_SYMBOL:
        # Confident code edges first; inferred and doc links are the first to go.
        kept_edges.sort(key=lambda e: (e["confidence"] != "EXTRACTED", e["edge_type"] == "DOCUMENTS"))
        kept_edges = kept_edges[: max_symbols * VIEWER_EDGES_PER_SYMBOL]
    return kept_nodes, kept_edges, {
        "shown_symbols": len(keep),
        "total_symbols": len(symbols),
        "shown_edges": len(kept_edges),
        "total_edges": total_edges,
    }


def build_viewer_payload(
    repo_root: Path,
    *,
    max_symbols: int = VIEWER_MAX_SYMBOLS,
    path: str = "",
    scope_symbols: int = VIEWER_SCOPE_SYMBOLS,
) -> dict[str, Any]:
    """Assemble JSON payload covering Structure, Memories, and History layers.

    With `path`, only the symbols under that folder (or file) and the edges between them.
    Without it, a repository past `scope_symbols` gets no nodes, only `needs_scope`.
    """
    root = repo_root.resolve()
    git_ctx = get_git_context(root)
    scope = path.strip().strip("/")
    scope = "" if scope == "." else scope
    with CognoiaDB(root, enable_vec=False) as db:
        memories = [asdict(m) for m in db.list_memories()]
        total = db.count_symbols(git_ctx.branch)
        if not scope and total > scope_symbols:
            return {
                "branch": git_ctx.branch,
                "stats": db.stats(branch=git_ctx.branch),
                "telemetry": db.get_telemetry_summary(),
                "nodes": [],
                "edges": [],
                "truncated": None,
                "needs_scope": {"total_symbols": total, "limit": scope_symbols},
                "scope": "",
                "memories": memories,
                "memory_edges": [],
            }
        nodes = [dict(r) for r in db.get_all_nodes(git_ctx.branch, scope or None)]
        edges = [dict(r) for r in db.get_all_edges(git_ctx.branch, scope or None)]
        for m in memories:  # a path anchor is drawn to its file node (a handoff only lists files)
            for lnk in m["links"]:
                if "::" not in lnk["target_id"] and m["kind"] != SESSION_KIND:
                    lnk["target_id"] = f"{git_ctx.branch}:{lnk['target_id']}::<file>"
        anchored = {lnk["target_id"] for m in memories for lnk in m["links"]}
        nodes, edges, truncated = _limit_graph(nodes, edges, anchored, max_symbols)

        memory_edges: list[dict[str, str]] = []
        for m in memories:
            for lnk in m["links"]:
                memory_edges.append(
                    {
                        "src_id": m["id"],
                        "dst_id": lnk["target_id"],
                        "edge_type": lnk["relation"],
                        "layer": "memories",
                    }
                )
            if m["supersedes_id"]:
                memory_edges.append(
                    {
                        "src_id": m["id"],
                        "dst_id": m["supersedes_id"],
                        "edge_type": "SUPERSEDES",
                        "layer": "history",
                    }
                )

        stats = db.stats(branch=git_ctx.branch)
        telemetry = db.get_telemetry_summary()
        return {
            "branch": git_ctx.branch,
            "stats": stats,
            "telemetry": telemetry,
            "nodes": nodes,
            "edges": edges,
            "truncated": truncated,
            "scope": scope,
            "memories": memories,
            "memory_edges": memory_edges,
        }


def _db_stamp(root: Path) -> tuple[float, float]:
    db_path = structure_db_path(root)
    wal = db_path.with_name(db_path.name + "-wal")
    return (
        db_path.stat().st_mtime if db_path.exists() else 0.0,
        wal.stat().st_mtime if wal.exists() else 0.0,
    )


_DIAG_CACHE: dict[tuple[str, str], tuple[tuple[float, ...], dict[str, Any]]] = {}
_DIAG_LOCK = threading.Lock()


def _cached_diagnostics(root: Path) -> dict[str, Any]:
    """Diagnostics take seconds on a large repo (centrality, distances, unused-symbol scan); the
    result is kept until the code or the memory database changes. The stamp is read before the
    databases are opened, since opening one touches its -wal file."""
    mem = memory_db_path(root)
    stamp = (*_db_stamp(root), mem.stat().st_mtime if mem.exists() else 0.0)
    branch = get_git_context(root).branch
    key = (str(root), branch)
    with _DIAG_LOCK:
        hit = _DIAG_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        with CognoiaDB(root, enable_vec=False) as db:
            diag = analyze_graph_diagnostics(db, branch)
        _DIAG_CACHE[key] = (stamp, diag)
        return diag


def _svg_node_color(kind: str, status: str | None = None) -> str:
    if status == "superseded":
        return "#6b7280"
    if status in ("stale", "needs_review"):
        return "#fbbf24"
    if status == "active":
        return "#c084fc"
    if kind in ("class", "interface", "enum"):
        return "#818cf8"
    if kind == "table":
        return "#34d399"
    if kind in ("doc_section", "notebook_cell"):
        return "#2dd4bf"
    if kind == "file":
        return "#64748b"
    return "#38bdf8"


def _svg_cluster_key(node: dict[str, Any]) -> str:
    """Cluster by community; a node without one (index interrupted or still running) goes to
    its folder, never into community 0 or one fake community holding everything."""
    raw = node.get("community_id")
    if raw is not None:
        return f"c:{int(raw):08d}"
    return f"d:{PurePosixPath(node.get('file_path') or '').parent}"


def render_graph_svg(repo_root: Path, *, include_files: bool = False) -> str:
    """Render a standalone clustered SVG image of the Cognoia code and memory graph."""
    payload = build_viewer_payload(repo_root)
    width, height = 1400, 960
    cx, cy = width / 2, height / 2

    struct_nodes = [n for n in payload["nodes"] if include_files or n["kind"] != "file"]
    if not struct_nodes and payload["nodes"]:
        struct_nodes = payload["nodes"]

    communities: dict[str, list[dict[str, Any]]] = {}
    for n in struct_nodes:
        communities.setdefault(_svg_cluster_key(n), []).append(n)

    pos: dict[str, tuple[float, float]] = {}
    cids = sorted(communities.keys())
    outer_r = min(width, height) * 0.34
    for ci, cid in enumerate(cids):
        ang_c = (2 * math.pi * ci) / max(1, len(cids))
        gx = cx + (math.cos(ang_c) * outer_r if len(cids) > 1 else 0.0)
        gy = cy + (math.sin(ang_c) * outer_r if len(cids) > 1 else 0.0)
        members = communities[cid]
        inner_r = min(140.0, 26.0 + len(members) * 4.5) if len(members) > 1 else 0.0
        for mi, n in enumerate(members):
            ang_m = (2 * math.pi * mi) / max(1, len(members))
            pos[n["id"]] = (gx + math.cos(ang_m) * inner_r, gy + math.sin(ang_m) * inner_r)

    active_mems = [m for m in payload["memories"] if m["status"] != "superseded"]
    for mi, m in enumerate(active_mems):
        ang_m = (2 * math.pi * mi) / max(1, len(active_mems))
        pos[m["id"]] = (cx + math.cos(ang_m) * 90.0, cy + math.sin(ang_m) * 90.0)

    parts: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" style="background:#0f172a;font-family:system-ui,sans-serif;">'
        ),
        (
            '<defs><marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="5" '
            'markerHeight="5" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" '
            'fill="#64748b"/></marker></defs>'
        ),
        (
            f'<text x="24" y="34" fill="#38bdf8" font-size="18" font-weight="bold">'
            f'Cognoia — {html.escape(str(payload["branch"]))} '
            f'(nodes={len(struct_nodes)}, memories={len(active_mems)})</text>'
        ),
    ]

    for e in payload["edges"]:
        p1 = pos.get(e["src_id"])
        p2 = pos.get(e["dst_id"])
        if p1 and p2:
            parts.append(
                f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" y2="{p2[1]:.1f}" '
                'stroke="#475569" stroke-opacity="0.45" stroke-width="1" marker-end="url(#arrow)"/>'
            )

    for e in payload["memory_edges"]:
        p1 = pos.get(e["src_id"])
        p2 = pos.get(e["dst_id"])
        if p1 and p2:
            parts.append(
                f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p2[0]:.1f}" y2="{p2[1]:.1f}" '
                'stroke="#c084fc" stroke-opacity="0.6" stroke-width="1.3" stroke-dasharray="4 3"/>'
            )

    for n in struct_nodes:
        px, py = pos[n["id"]]
        deg = int(n.get("degree_score") or 1)
        r = min(14.0, 4.5 + math.sqrt(deg) * 1.4)
        col = _svg_node_color(str(n["kind"]))
        label = html.escape(str(n["name"])[:24])
        parts.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{r:.1f}" fill="{col}" stroke="#0f172a" stroke-width="1.2"/>'
        )
        if deg >= 3 or len(struct_nodes) <= 80:
            parts.append(
                f'<text x="{px:.1f}" y="{py + r + 11:.1f}" fill="#cbd5e1" '
                f'font-size="10" text-anchor="middle">{label}</text>'
            )

    for m in active_mems:
        px, py = pos[m["id"]]
        col = _svg_node_color("memory", str(m["status"]))
        label = html.escape(str(m["title"])[:26])
        parts.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="8" fill="{col}" stroke="#ffffff" stroke-width="1.2"/>'
        )
        parts.append(
            f'<text x="{px:.1f}" y="{py + 19:.1f}" fill="#e9d5ff" '
            f'font-size="10" text-anchor="middle">{label}</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def export_graph_file(repo_root: Path, output_path: Path) -> Path:
    """Export standalone `.svg` or self-contained `.html` graph visualization."""
    root = repo_root.resolve()
    out = output_path.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix.lower() == ".svg":
        out.write_text(render_graph_svg(root), encoding="utf-8")
        return out

    payload = build_viewer_payload(root)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
        diag = analyze_graph_diagnostics(db, git_ctx.branch)
        # Both variants, so the exported page can toggle tests without a server.
        arch = {
            "plain": build_architecture(db, git_ctx.branch, root),
            "tests": build_architecture(db, git_ctx.branch, root, include_tests=True),
        }
        dataview = {
            "plain": build_data_view(db, git_ctx.branch, root),
            "tests": build_data_view(db, git_ctx.branch, root, include_tests=True),
        }
    out.write_text(
        _render_html(embedded_data=payload, embedded_diag=diag, embedded_arch=arch, embedded_dataview=dataview),
        encoding="utf-8",
    )
    return out


class TabPresence:
    """Tracks open viewer tabs so the server can stop once the last one is closed.

    Each tab pings `/api/ping?tab=<id>` every few seconds and sends `/api/bye?tab=<id>`
    when it closes. A reload sends `bye` and the new page pings right away, so the
    grace period keeps the server alive across reloads.
    """

    def __init__(
        self,
        *,
        stale_after: float = 90.0,
        grace: float = 30.0,
        never_opened_after: float = 600.0,
        clock: Any = time.monotonic,
    ) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._tabs: dict[str, float] = {}
        self._started = clock()
        self._empty_since: float | None = None
        self.stale_after = stale_after  # hidden tabs may ping only once a minute
        self.grace = grace
        self.never_opened_after = never_opened_after

    def ping(self, tab: str) -> None:
        """Record that viewer tab `tab` is alive now (heartbeat); clears the empty-since timer."""
        with self._lock:
            self._tabs[tab] = self._clock()
            self._empty_since = None

    def bye(self, tab: str) -> None:
        """Mark `tab` as closed; starts the grace countdown once no tabs remain."""
        with self._lock:
            self._tabs.pop(tab, None)
            if not self._tabs:
                self._empty_since = self._clock()

    def should_stop(self) -> bool:
        """True when the server can stop: the last tab left more than `grace` ago, or no tab
        connected within `never_opened_after`. Prunes tabs that stopped pinging."""
        now = self._clock()
        with self._lock:
            for tab, seen in list(self._tabs.items()):
                if now - seen > self.stale_after:
                    del self._tabs[tab]
                    if not self._tabs:
                        self._empty_since = now
            if self._tabs:
                return False
            if self._empty_since is None:  # no tab has ever connected
                return now - self._started > self.never_opened_after
            return now - self._empty_since > self.grace


def make_viewer_handler(
    repo_root: Path, presence: TabPresence | None = None
) -> type[BaseHTTPRequestHandler]:
    """Create an HTTP request handler bound to `repo_root`."""
    resolved = repo_root.resolve()

    def _tab_id(path: str) -> str:
        return (parse_qs(urlparse(path).query).get("tab") or ["default"])[0][:64]

    class ViewerHandler(BaseHTTPRequestHandler):
        """Serves the viewer page and its JSON/SVG API endpoints for the bound repository."""

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _presence(self) -> bool:
            route = urlparse(self.path).path
            if route not in ("/api/ping", "/api/bye"):
                return False
            if presence is not None:
                (presence.ping if route == "/api/ping" else presence.bye)(_tab_id(self.path))
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("X-Cognoia-Autostop", "1" if presence is not None else "0")
            self.end_headers()
            return True

        def do_POST(self) -> None:  # navigator.sendBeacon uses POST
            """Drain the request body, then handle ping/bye beacons; other POSTs get 404."""
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if not self._presence():
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def do_GET(self) -> None:
            """Serve the viewer page, presence pings, and the read-only JSON/SVG API routes."""
            if self._presence():
                return
            if self.path == "/" or self.path.startswith("/?"):
                body = _render_html().encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path == "/api/graph":
                self._send_json(build_viewer_payload(resolved, path=(query.get("path") or [""])[0]))
                return

            if self.path == "/api/graph.svg":
                svg_bytes = render_graph_svg(resolved).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="cognoia-graph.svg"')
                self.send_header("Content-Length", str(len(svg_bytes)))
                self.end_headers()
                self.wfile.write(svg_bytes)
                return

            if self.path == "/api/diagnostics":
                self._send_json(_cached_diagnostics(resolved))
                return

            if url.path == "/api/architecture":
                tests = query.get("tests", ["0"])[0] == "1"
                scope = (query.get("scope") or [""])[0]
                git_ctx = get_git_context(resolved)
                with CognoiaDB(resolved, enable_vec=False) as db:
                    arch = build_architecture(db, git_ctx.branch, resolved, include_tests=tests, scope=scope)
                self._send_json(arch)
                return

            if url.path == "/api/architecture/edge":
                git_ctx = get_git_context(resolved)
                with CognoiaDB(resolved, enable_vec=False) as db:
                    links = edge_links(
                        db,
                        git_ctx.branch,
                        query.get("src") or [],
                        query.get("dst") or [],
                        scope=(query.get("scope") or [""])[0],
                        include_tests=query.get("tests", ["0"])[0] == "1",
                    )
                self._send_json(links)
                return

            if url.path == "/api/data":
                tests = parse_qs(url.query).get("tests", ["0"])[0] == "1"
                git_ctx = get_git_context(resolved)
                with CognoiaDB(resolved, enable_vec=False) as db:
                    view = build_data_view(db, git_ctx.branch, resolved, include_tests=tests)
                self._send_json(view)
                return

            if url.path == "/api/quests":
                from cognoia.viewer.quest_view import build_questboard_view

                self._send_json(build_questboard_view(resolved))
                return

            if url.path == "/api/tour":
                from cognoia.ast_engine.tour import build_tour

                git_ctx = get_git_context(resolved)
                with CognoiaDB(resolved, enable_vec=False) as db:
                    self._send_json(build_tour(db, git_ctx.branch, resolved))
                return

            if url.path == "/api/impact":
                from cognoia.ast_engine.impact import diff_impact

                base = (query.get("base") or ["HEAD"])[0] or "HEAD"
                git_ctx = get_git_context(resolved)
                with CognoiaDB(resolved, enable_vec=False) as db:
                    self._send_json(diff_impact(db, git_ctx.branch, resolved, base=base))
                return

            if self.path.startswith("/api/history/"):
                mem_id = unquote(self.path.removeprefix("/api/history/"))
                with CognoiaDB(resolved, enable_vec=False) as db:
                    chain = [asdict(m) for m in db.get_memory_history(mem_id)]
                self._send_json({"memory_id": mem_id, "versions": chain})
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def log_message(self, format: str, *args: object) -> None:
            """Silence the default per-request logging so the console stays quiet."""
            return

    return ViewerHandler


class _ViewerServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        """Swallow BrokenPipe/ConnectionReset (a tab left mid-response); report real failures."""
        # A tab closed or reloaded mid-response (BrokenPipe/ConnectionReset) is normal for
        # a local viewer; only print tracebacks for real failures.
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)


def serve_viewer(
    repo_root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    auto_stop: bool = True,
    presence: TabPresence | None = None,
) -> None:
    """Start the local Cognoia web viewer.

    With `auto_stop`, the server exits 30 seconds after the last browser tab closes
    (or after 10 minutes if no tab ever connects). Ctrl+C always works.
    """
    tracker = (presence or TabPresence()) if auto_stop else None
    handler = make_viewer_handler(repo_root, tracker)
    server = _ViewerServer((host, port), handler)
    url = f"http://{host}:{port}/"

    if tracker is not None:

        def _watch() -> None:
            while not tracker.should_stop():
                time.sleep(1)
            server.shutdown()

        threading.Thread(target=_watch, name="cognoia-viewer-autostop", daemon=True).start()

    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
