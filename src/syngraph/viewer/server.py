"""Lightweight local HTTP server and interactive UI for inspecting SynGraph layers."""

from __future__ import annotations

import json
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from syngraph.ast_engine.graph_ops import analyze_graph_diagnostics
from syngraph.git_bridge.diff import get_git_context
from syngraph.storage.db import SynGraphDB

_VIEWER_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>SynGraph Local Viewer</title>
  <style>
    :root { --bg: #0f172a; --panel: #1e293b; --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8; --mem: #c084fc; --warn: #fbbf24; }
    body { margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); display: grid; grid-template-columns: 280px 1fr 340px; height: 100vh; }
    aside, main { padding: 16px; overflow: auto; }
    aside { background: var(--panel); border-right: 1px solid #334155; }
    #details { border-left: 1px solid #334155; border-right: none; }
    h1 { font-size: 18px; margin: 0 0 12px; color: var(--accent); }
    h2 { font-size: 13px; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); margin: 16px 0 8px; }
    label { display: flex; align-items: center; gap: 8px; margin: 6px 0; cursor: pointer; font-size: 14px; }
    input[type="search"] { width: 100%; padding: 8px 10px; border-radius: 6px; border: 1px solid #475569; background: #0f172a; color: var(--text); box-sizing: border-box; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; background: #334155; margin-right: 4px; }
    .pill.stale { background: #78350f; color: var(--warn); }
    .pill.memory { background: #581c87; color: #e9d5ff; }
    .card { background: #0f172a; border: 1px solid #334155; border-radius: 8px; padding: 10px; margin-bottom: 8px; cursor: pointer; }
    .card:hover { border-color: var(--accent); }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px; }
    .edge-item { font-size: 12px; color: var(--muted); padding: 4px 0; border-bottom: 1px solid #1e293b; }
  </style>
</head>
<body>
  <aside>
    <h1>SynGraph Viewer</h1>
    <div id="meta" style="font-size:12px;color:#94a3b8;margin-bottom:12px;"></div>
    <input id="search" type="search" placeholder="Filter symbols or memories..." />
    <h2>Layers</h2>
    <label><input type="checkbox" id="layer-structure" checked /> Estrutura (AST / SQL / Docs)</label>
    <label><input type="checkbox" id="layer-memories" checked /> Memórias (Active / Stale)</label>
    <label><input type="checkbox" id="layer-history" /> Histórico (Superseded)</label>
    <h2>Diagnostics</h2>
    <div id="diag" style="font-size:12px;line-height:1.5;color:#cbd5e1;"></div>
    <h2>Token Telemetry (Est.)</h2>
    <div id="telemetry" style="font-size:12px;line-height:1.5;color:#cbd5e1;"></div>
    <h2>Stats</h2>
    <div id="stats" style="font-size:13px;line-height:1.6;"></div>
  </aside>
  <main>
    <h2>Nodes &amp; Memories</h2>
    <div id="grid" class="grid"></div>
  </main>
  <aside id="details">
    <h2>Inspector</h2>
    <div id="inspector" style="font-size:13px;color:#94a3b8;">Select any node or memory card.</div>
  </aside>
  <script>
    let DATA = null;
    async function load() {
      const res = await fetch('/api/graph');
      DATA = await res.json();
      document.getElementById('meta').textContent = `Branch: ${DATA.branch}`;
      document.getElementById('stats').innerHTML = Object.entries(DATA.stats).map(([k,v]) => `<div>${k}: <b>${v}</b></div>`).join('');
      const tel = DATA.telemetry || {};
      document.getElementById('telemetry').innerHTML = `<div>delivered: <b>${tel.tokens_delivered||0}</b> · saved_est: <b>${tel.estimated_tokens_saved||0}</b> (${tel.estimated_savings_pct||0}%)</div><div>gated_skips: <b>${tel.gated_skips||0}</b> · guard_redirects: <b>${tel.guard_redirects||0}</b></div>`;
      const dRes = await fetch('/api/diagnostics');
      const DIAG = await dRes.json();
      const s = DIAG.summary || {};
      const sugs = (DIAG.suggestions || []).slice(0, 4).map(x => `<div style="margin-top:6px;"><span class="pill stale">${x.severity}</span>${x.message}</div>`).join('');
      document.getElementById('diag').innerHTML = `<div>cycles: <b>${s.circular_dependencies||0}</b> · diameter: <b>${s.diameter||0}</b> · cross: <b>${s.cross_community_ratio||0}</b></div>` + sugs;
      render();
    }
    function render() {
      if (!DATA) return;
      const showStruct = document.getElementById('layer-structure').checked;
      const showMem = document.getElementById('layer-memories').checked;
      const showHist = document.getElementById('layer-history').checked;
      const q = document.getElementById('search').value.toLowerCase();
      const grid = document.getElementById('grid');
      grid.innerHTML = '';

      if (showStruct) {
        for (const n of DATA.nodes) {
          if (q && !n.name.toLowerCase().includes(q) && !(n.file_path||'').toLowerCase().includes(q)) continue;
          const el = document.createElement('div');
          el.className = 'card';
          el.innerHTML = `<span class="pill">${n.kind}</span><b>${n.name}</b><div style="font-size:11px;color:#94a3b8;margin-top:4px;">${n.file_path}:${n.start_line||1}</div>`;
          el.onclick = () => inspectNode(n);
          grid.appendChild(el);
        }
      }
      if (showMem || showHist) {
        for (const m of DATA.memories) {
          if (m.status === 'superseded' && !showHist) continue;
          if (m.status !== 'superseded' && !showMem) continue;
          if (q && !m.title.toLowerCase().includes(q) && !m.body.toLowerCase().includes(q)) continue;
          const el = document.createElement('div');
          el.className = 'card';
          const cls = (m.status === 'stale' || m.status === 'needs_review') ? 'stale' : 'memory';
          el.innerHTML = `<span class="pill ${cls}">${m.kind} · ${m.status}</span><b>${m.title}</b><div style="font-size:11px;color:#94a3b8;margin-top:4px;">v${m.version}</div>`;
          el.onclick = () => inspectMemory(m);
          grid.appendChild(el);
        }
      }
    }
    function inspectNode(n) {
      const edges = DATA.edges.filter(e => e.src_id === n.id || e.dst_id === n.id);
      document.getElementById('inspector').innerHTML =
        `<h3>${n.name}</h3><div><span class="pill">${n.kind}</span></div><p><code>${n.signature||''}</code></p><p>${n.file_path}:${n.start_line}-${n.end_line}</p><h2>Edges (${edges.length})</h2>` +
        edges.map(e => `<div class="edge-item">${e.edge_type}: ${e.src_id} &rarr; ${e.dst_id}</div>`).join('');
    }
    async function inspectMemory(m) {
      const res = await fetch('/api/history/' + encodeURIComponent(m.id));
      const hist = await res.json();
      document.getElementById('inspector').innerHTML =
        `<h3>${m.title}</h3><div><span class="pill memory">${m.status} · v${m.version}</span></div><p>${m.body}</p><h2>History (${hist.versions.length})</h2>` +
        hist.versions.map(v => `<div class="edge-item">v${v.version} [${v.status}]: ${v.title}</div>`).join('');
    }
    ['layer-structure','layer-memories','layer-history'].forEach(id => document.getElementById(id).onchange = render);
    document.getElementById('search').oninput = render;
    load();
  </script>
</body>
</html>
"""


def build_viewer_payload(repo_root: Path) -> dict[str, Any]:
    """Assemble JSON payload covering Structure, Memories, and History layers."""
    root = repo_root.resolve()
    git_ctx = get_git_context(root)
    with SynGraphDB(root, enable_vec=False) as db:
        nodes = [dict(r) for r in db.get_all_nodes(git_ctx.branch)]
        edges = [dict(r) for r in db.get_all_edges(git_ctx.branch)]
        memories = [asdict(m) for m in db.list_memories()]

        # Add memory anchor edges and SUPERSEDES edges for graph visualization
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
            "memories": memories,
            "memory_edges": memory_edges,
        }


def make_viewer_handler(repo_root: Path) -> type[BaseHTTPRequestHandler]:
    """Create an HTTP request handler bound to `repo_root`."""
    resolved = repo_root.resolve()

    class ViewerHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                body = _VIEWER_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/graph":
                self._send_json(build_viewer_payload(resolved))
                return

            if self.path == "/api/diagnostics":
                git_ctx = get_git_context(resolved)
                with SynGraphDB(resolved, enable_vec=False) as db:
                    diag = analyze_graph_diagnostics(db, git_ctx.branch)
                self._send_json(diag)
                return

            if self.path.startswith("/api/history/"):
                mem_id = unquote(self.path.removeprefix("/api/history/"))
                with SynGraphDB(resolved, enable_vec=False) as db:
                    chain = [asdict(m) for m in db.get_memory_history(mem_id)]
                self._send_json({"memory_id": mem_id, "versions": chain})
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

        def log_message(self, format: str, *args: object) -> None:
            return

    return ViewerHandler


def serve_viewer(
    repo_root: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    """Start local SynGraph web viewer server."""
    handler = make_viewer_handler(repo_root)
    server = ThreadingHTTPServer((host, port), handler)
    url = f"http://{host}:{port}/"
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        server.server_close()
