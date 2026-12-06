"""SynGraph CLI entrypoint."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from syngraph.agents.claude_hooks import dispatch_hook_stdin
from syngraph.agents.mcp_server import run_mcp_server
from syngraph.agents.setup import SUPPORTED_AGENTS, setup_agent
from syngraph.ast_engine.graph_ops import analyze_graph_diagnostics, god_nodes
from syngraph.ast_engine.indexer import index_repository
from syngraph.config import (
    SynGraphConfig,
    ensure_gitignore_entries,
    load_config,
    memories_jsonl_path,
    save_config,
)
from syngraph.git_bridge.diff import get_git_context
from syngraph.git_bridge.hooks import install_git_hooks, uninstall_git_hooks
from syngraph.memory_engine.embeddings import get_embedder
from syngraph.memory_engine.lifecycle import revalidate_memory, store_memory, supersede_memory
from syngraph.memory_engine.retriever import HybridRetriever
from syngraph.storage.db import SynGraphDB
from syngraph.storage.sync_jsonl import export_memories, import_memories
from syngraph.viewer.server import serve_viewer

app = typer.Typer(
    name="syngraph",
    help="Structural code graph + versioned episodic memory for coding agents.",
    no_args_is_help=True,
)
sync_app = typer.Typer(help="Export or import `.syngraph/memories.jsonl`.")
hooks_app = typer.Typer(help="Manage Git or agent hooks.")
git_hooks_app = typer.Typer(help="Install or remove incremental Git hooks.")

hooks_app.add_typer(git_hooks_app, name="git")
app.add_typer(sync_app, name="sync")
app.add_typer(hooks_app, name="hooks")

console = Console()
RepoPathOption = Annotated[Path, typer.Option("--path", "-p", help="Repository root path.")]


def _resolve_root(path: Path) -> Path:
    return path.resolve()


@app.command()
def init(
    path: RepoPathOption = Path("."),
    no_vec: Annotated[
        bool, typer.Option("--no-vec", help="Use FTS5-only light mode without vector extensions.")
    ] = False,
    mode: Annotated[
        str, typer.Option("--mode", help="Operating mode: standard | light | team.")
    ] = "standard",
    dim: Annotated[
        int, typer.Option("--dim", help="Dense embedding dimension (1024 default for BGE-M3).")
    ] = 1024,
) -> None:
    """Initialize `.syngraph/` databases, config, and index the repository."""
    root = _resolve_root(path)
    effective_mode = "light" if no_vec else mode
    cfg = SynGraphConfig(
        mode=effective_mode,
        embedding_dim=dim,
        use_vec=not no_vec and effective_mode != "light",
    )
    save_config(root, cfg)
    ensure_gitignore_entries(root)

    summary = index_repository(root, full=True, enable_vec=cfg.vec_enabled, cfg=cfg)
    console.print(
        f"[green]Initialized SynGraph[/green] on branch [bold]{summary.branch}[/bold] "
        f"(mode={cfg.mode}, files={summary.files_indexed}, "
        f"nodes={summary.nodes_total}, edges={summary.edges_total})."
    )


@app.command()
def index(
    path: RepoPathOption = Path("."),
    full: Annotated[
        bool, typer.Option("--full", help="Rebuild structure.db from scratch for current branch.")
    ] = False,
    diff: Annotated[
        bool, typer.Option("--diff/--no-diff", help="Use incremental git diff (default).")
    ] = True,
    no_vec: Annotated[
        bool, typer.Option("--no-vec", help="Disable vector table initialization.")
    ] = False,
) -> None:
    """Index code structure incrementally via Git diff or rebuild with `--full`."""
    root = _resolve_root(path)
    cfg = load_config(root)
    use_full = full or (not diff)
    summary = index_repository(
        root,
        full=use_full,
        enable_vec=False if no_vec else cfg.vec_enabled,
        cfg=cfg,
    )
    console.print(
        f"[green]Indexed[/green] branch=[bold]{summary.branch}[/bold] "
        f"indexed={summary.files_indexed} skipped={summary.files_skipped} "
        f"deleted={summary.files_deleted} nodes={summary.nodes_total} edges={summary.edges_total}"
    )
    if summary.stale_triggered or summary.needs_review_triggered:
        console.print(
            f"[yellow]Staleness alerts:[/yellow] stale={summary.stale_triggered}, "
            f"needs_review={summary.needs_review_triggered}. Run `syngraph stale` to inspect."
        )


@app.command()
def query(
    text: Annotated[str, typer.Argument(help="Symbol name or search query.")],
    scope: Annotated[str, typer.Option("--scope", help="Search scope: all | code | memory.")] = "all",
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results per category.")] = 6,
    rerank: Annotated[
        bool, typer.Option("--rerank", help="Enable ColBERT re-ranking on ambiguous WEAK pairs.")
    ] = False,
    no_vec: Annotated[bool, typer.Option("--no-vec", help="Force FTS5-only search.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Hybrid search across code symbols and versioned memories."""
    root = _resolve_root(path)
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    use_vec = False if no_vec else cfg.vec_enabled
    embedder = get_embedder(cfg) if use_vec else None

    with SynGraphDB(root, config=cfg, enable_vec=use_vec) as db:
        retriever = HybridRetriever(db, embedder=embedder)
        res = retriever.search(
            text,
            branch=git_ctx.branch,
            scope=scope,
            limit=limit,
            rerank=rerank,
        )

        if not res.hits:
            console.print(f"[dim]No matches found (confidence={res.confidence}).[/dim]")
            return

        table = Table(title=f"SynGraph Query [{res.confidence}] ({git_ctx.branch})")
        table.add_column("Type")
        table.add_column("ID", style="cyan")
        table.add_column("Title")
        table.add_column("Location / Summary")
        table.add_column("Channel")

        for hit in res.hits:
            loc = (
                f"{hit.file_path}:{hit.start_line}-{hit.end_line}"
                if hit.file_path
                else hit.summary[:60]
            )
            table.add_row(hit.entity_type, hit.entity_id, hit.title, loc, hit.match_reason)
        console.print(table)

        for hit in res.hits:
            if hit.entity_type == "code":
                for m in db.get_memories_for_target(hit.entity_id):
                    console.print(
                        f"  [magenta]Memory [{m['status']}][/magenta] ({m['kind']}) "
                        f"[bold]{m['title']}[/bold]: {m['body']}"
                    )


@app.command()
def remember(
    title: Annotated[str, typer.Option("--title", "-t", help="Short summary title.")],
    body: Annotated[str, typer.Option("--body", "-b", help="Detailed memory content.")],
    kind: Annotated[
        str,
        typer.Option(
            "--kind", "-k", help="decision | bugfix | gotcha | constraint | notebook_finding"
        ),
    ] = "decision",
    scope: Annotated[
        str, typer.Option("--scope", "-s", help="symbol | module | global")
    ] = "symbol",
    target: Annotated[
        list[str] | None, typer.Option("--target", help="Target node ID or file path (repeatable).")
    ] = None,
    relation: Annotated[
        str, typer.Option("--relation", "-r", help="ABOUT | FIXED_IN | CONSTRAINS | OBSERVED_IN")
    ] = "ABOUT",
    supersedes: Annotated[
        str | None, typer.Option("--supersedes", help="Previous memory ID to supersede.")
    ] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Store a versioned episodic memory anchored to symbols, files, or global scope."""
    root = _resolve_root(path)
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    embedder = get_embedder(cfg)
    target_kind = "file" if scope == "module" else "node"
    links = [
        {"target_id": t, "target_kind": target_kind, "relation": relation}
        for t in (target or [])
    ]

    with SynGraphDB(root, config=cfg, enable_vec=cfg.vec_enabled) as db:
        mem_id = store_memory(
            db,
            kind=kind,
            title=title,
            body=body,
            branch=git_ctx.branch,
            commit_sha=git_ctx.head_sha,
            scope=scope,
            targets=links,
            supersedes_id=supersedes,
            embedder=embedder,
        )
    console.print(
        f"[green]Stored memory[/green] id=[bold]{mem_id}[/bold] scope={scope} targets={len(links)}"
    )


@app.command()
def stale(
    confirm: Annotated[
        str | None, typer.Option("--confirm", help="Revalidate a stale/needs_review memory ID.")
    ] = None,
    supersede: Annotated[
        str | None, typer.Option("--supersede", help="Mark a memory ID as superseded.")
    ] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """List or resolve `stale` and `needs_review` memories."""
    root = _resolve_root(path)
    with SynGraphDB(root, enable_vec=False) as db:
        if confirm:
            revalidate_memory(db, confirm)
            console.print(f"[green]Confirmed memory[/green] {confirm} -> active")
            return
        if supersede:
            supersede_memory(db, supersede)
            console.print(f"[yellow]Superseded memory[/yellow] {supersede}")
            return

        pending = db.list_memories(statuses=["stale", "needs_review"])
        if not pending:
            console.print("[green]No stale or needs_review memories.[/green]")
            return

        table = Table(title="Pending Staleness Review")
        table.add_column("ID", style="cyan")
        table.add_column("Status", style="yellow")
        table.add_column("Kind")
        table.add_column("Title")
        table.add_column("Targets")
        for mem in pending:
            targets_str = ", ".join(lnk["target_id"] for lnk in mem.links)
            table.add_row(mem.id, mem.status, mem.kind, mem.title, targets_str)
        console.print(table)


@app.command()
def stats(
    json_output: Annotated[
        bool, typer.Option("--json", help="Print graph and token telemetry stats as JSON.")
    ] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Show graph size, hub nodes, memory counts, and estimated token savings."""
    root = _resolve_root(path)
    git_ctx = get_git_context(root)
    with SynGraphDB(root, enable_vec=False) as db:
        s = db.stats(branch=git_ctx.branch)
        hubs = god_nodes(db, git_ctx.branch, limit=5)
        telemetry = db.get_telemetry_summary()

    if json_output:
        typer.echo(
            json.dumps(
                {"branch": git_ctx.branch, "stats": s, "hubs": hubs, "telemetry": telemetry},
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    console.print(
        f"Branch [bold]{git_ctx.branch}[/bold] ({git_ctx.head_sha[:8]}): "
        f"files={s['files']} nodes={s['nodes']} edges={s['edges']} "
        f"memories_active={s['memories_active']} memories_stale={s['memories_stale']}"
    )
    console.print(
        f"Token Telemetry (est. vs full-file reads): events={telemetry['events']} "
        f"delivered={telemetry['tokens_delivered']} baseline={telemetry['baseline_tokens']} "
        f"saved_est={telemetry['estimated_tokens_saved']} ({telemetry['estimated_savings_pct']}%) "
        f"gated_skips={telemetry['gated_skips']} guard_redirects={telemetry['guard_redirects']}"
    )
    if hubs:
        table = Table(title="Top Hub Symbols")
        table.add_column("Symbol", style="cyan")
        table.add_column("Kind")
        table.add_column("Degree")
        table.add_column("File")
        for h in hubs:
            table.add_row(h["name"], h["kind"], str(h["degree_score"]), h["file_path"])
        console.print(table)


@app.command()
def doctor(
    top: Annotated[int, typer.Option("--top", "-n", help="Top N items per diagnostic section.")] = 5,
    include_inferred: Annotated[
        bool,
        typer.Option("--include-inferred", help="Include INFERRED edges when checking call cycles."),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print machine-readable JSON diagnostics.")
    ] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Analyze graph centrality, betweenness, circular dependencies, distances, and memory hotspots."""
    root = _resolve_root(path)
    git_ctx = get_git_context(root)
    with SynGraphDB(root, enable_vec=False) as db:
        report = analyze_graph_diagnostics(
            db,
            git_ctx.branch,
            top_k=top,
            include_inferred_cycles=include_inferred,
        )

    if json_output:
        typer.echo(json.dumps(report, indent=2, ensure_ascii=False))
        return

    s = report["summary"]
    console.print(
        f"[bold]SynGraph Diagnostics[/bold] branch={s_branch} "
        if (s_branch := report["branch"])
        else ""
    )
    console.print(
        f"nodes={s['nodes']} edges={s['edges']} communities={s['communities']} "
        f"components={s['weak_components']} avg_dist={s['avg_shortest_path']} "
        f"diameter={s['diameter']} cycles={s['circular_dependencies']} "
        f"cross_community_ratio={s['cross_community_ratio']}"
    )

    if report["circular_dependencies"]:
        cyc_tbl = Table(title="Circular Dependencies")
        cyc_tbl.add_column("Kind", style="red")
        cyc_tbl.add_column("Size")
        cyc_tbl.add_column("Cycle")
        for cyc in report["circular_dependencies"]:
            chain = " -> ".join(str(n["name"]) for n in cyc["nodes"])
            cyc_tbl.add_row(cyc["kind"], str(cyc["size"]), chain)
        console.print(cyc_tbl)

    if report["chokepoints"]:
        bw_tbl = Table(title="Chokepoints (Betweenness Centrality)")
        bw_tbl.add_column("Symbol", style="cyan")
        bw_tbl.add_column("Betweenness")
        bw_tbl.add_column("In")
        bw_tbl.add_column("Out")
        bw_tbl.add_column("File")
        for cp in report["chokepoints"]:
            bw_tbl.add_row(
                str(cp["name"]),
                str(cp["betweenness"]),
                str(cp["in_degree"]),
                str(cp["out_degree"]),
                str(cp["file_path"]),
            )
        console.print(bw_tbl)

    if report["suggestions"]:
        console.print("\n[bold yellow]Suggestions:[/bold yellow]")
        for sug in report["suggestions"]:
            console.print(f"  [{sug['severity']}] {sug['message']} -> {sug['suggested_action']}")


@app.command()
def setup(
    agent: Annotated[
        str,
        typer.Argument(help=f"Agent to configure: {', '.join(SUPPORTED_AGENTS)}"),
    ],
    path: RepoPathOption = Path("."),
) -> None:
    """Install Skill, MCP config, and hooks/rules for an AI coding agent."""
    root = _resolve_root(path)
    written = setup_agent(root, agent)
    console.print(f"[green]Configured {agent}[/green] ({len(written)} files):")
    for p in written:
        console.print(f"  - {p}")


@app.command()
def mcp(
    path: RepoPathOption = Path("."),
) -> None:
    """Start the FastMCP stdio server (used automatically by coding agents)."""
    run_mcp_server(_resolve_root(path))


@app.command()
def hook(
    event: Annotated[
        str,
        typer.Argument(help="Hook event: session-start | prompt-submit | pre-tool-use"),
    ],
    path: RepoPathOption = Path("."),
) -> None:
    """Handle an agent hook event from stdin and write JSON response to stdout."""
    raw = sys.stdin.read() if not sys.stdin.isatty() else "{}"
    out = dispatch_hook_stdin(_resolve_root(path), event, raw)
    typer.echo(out)


@app.command()
def view(
    port: Annotated[int, typer.Option("--port", help="HTTP port for local viewer.")] = 8765,
    no_open: Annotated[
        bool, typer.Option("--no-open", help="Do not automatically open web browser.")
    ] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Launch local web viewer for Structure, Memories, and History layers."""
    root = _resolve_root(path)
    console.print(f"[green]Serving SynGraph viewer[/green] at http://127.0.0.1:{port}/")
    serve_viewer(root, port=port, open_browser=not no_open)


@sync_app.command("export")
def sync_export(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Output JSONL path.")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Export memories from `memory.db` to `.syngraph/memories.jsonl`."""
    root = _resolve_root(path)
    out_path = file or memories_jsonl_path(root)
    with SynGraphDB(root, enable_vec=False) as db:
        count = export_memories(db, out_path)
    console.print(f"[green]Exported {count} memories[/green] to {out_path}")


@sync_app.command("import")
def sync_import(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Input JSONL path.")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Import memories from `.syngraph/memories.jsonl` into `memory.db`."""
    root = _resolve_root(path)
    in_path = file or memories_jsonl_path(root)
    with SynGraphDB(root, enable_vec=False) as db:
        imported, skipped = import_memories(db, in_path)
    console.print(
        f"[green]Imported {imported}[/green], skipped {skipped} existing memories from {in_path}"
    )


@git_hooks_app.command("install")
def git_hooks_install(
    path: RepoPathOption = Path("."),
) -> None:
    """Install incremental `post-commit`, `post-checkout`, and `post-merge` git hooks."""
    root = _resolve_root(path)
    installed = install_git_hooks(root)
    console.print(f"[green]Installed {len(installed)} git hooks.[/green]")


@git_hooks_app.command("uninstall")
def git_hooks_uninstall(
    path: RepoPathOption = Path("."),
) -> None:
    """Remove SynGraph blocks from git hooks."""
    root = _resolve_root(path)
    removed = uninstall_git_hooks(root)
    console.print(f"[yellow]Updated/removed {len(removed)} git hooks.[/yellow]")


if __name__ == "__main__":
    app()
