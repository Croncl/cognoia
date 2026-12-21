"""Cognoia CLI entrypoint."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from cognoia.agents.claude_hooks import dispatch_hook_stdin
from cognoia.agents.mcp_server import run_mcp_server
from cognoia.agents.onboarding import (
    EMBED_INSTALL_HINT,
    checklist,
    configure_agents,
    configured_agents,
    project_profile,
)
from cognoia.agents.setup import SUPPORTED_AGENTS, remove_agent_config, setup_agent
from cognoia.ast_engine.graph_ops import analyze_graph_diagnostics, god_nodes
from cognoia.ast_engine.indexer import IndexSummary, index_repository
from cognoia.config import (
    CognoiaConfig,
    cognoia_dir,
    config_path,
    ensure_gitignore_entries,
    load_config,
    memories_jsonl_path,
    memory_chunks_dir,
    remove_gitignore_entries,
    save_config,
)
from cognoia.git_bridge.diff import get_git_context
from cognoia.git_bridge.hooks import install_git_hooks, uninstall_git_hooks
from cognoia.health import run_health_check
from cognoia.memory_engine.anchors import resolve_anchors
from cognoia.memory_engine.embeddings import get_embedder, resolve_backend
from cognoia.memory_engine.evaluation import (
    MODES,
    EvalCase,
    add_case,
    eval_path,
    load_cases,
    run_eval,
)
from cognoia.memory_engine.lifecycle import (
    latest_session_summary,
    memory_author,
    revalidate_memory,
    store_memory,
    store_session_summary,
    supersede_memory,
)
from cognoia.memory_engine.protocol import (
    JUDGE_VERDICTS,
    build_protocol_body,
    compare_memories,
    judge_memories,
    protocol_gaps,
    suggest_topic_key,
)
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.memory_engine.safety import (
    SecretDetectedError,
    find_secrets,
    load_trust,
    split_by_trust,
)
from cognoia.sources import (
    Source,
    SourceError,
    embed_source_folder,
    index_source,
    list_sources,
    load_source,
    open_source,
    prepare_source,
    remove_source,
)
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import (
    export_chunks,
    export_memories,
    import_chunks,
    import_memories,
)
from cognoia.viewer.server import export_graph_file, serve_viewer

app = typer.Typer(
    name="cognoia",
    help="Structural code graph + versioned episodic memory for coding agents.",
    no_args_is_help=True,
)
sync_app = typer.Typer(help="Export or import memories (JSONL or compressed chunks) for Git sync.")
eval_app = typer.Typer(help="Measure retrieval quality on a set of questions with known answers.")
memory_app = typer.Typer(help="Curate memories: topics, suggestions, compare, judge, handoff.")
hooks_app = typer.Typer(help="Manage Git or agent hooks.")
git_hooks_app = typer.Typer(help="Install or remove incremental Git hooks.")

hooks_app.add_typer(git_hooks_app, name="git")
app.add_typer(sync_app, name="sync")
app.add_typer(memory_app, name="memory")
app.add_typer(eval_app, name="eval")
app.add_typer(hooks_app, name="hooks")

from cognoia.quests.cli import quest_app

app.add_typer(quest_app, name="quest")

console = Console()
RepoPathOption = Annotated[Path, typer.Option("--path", "-p", help="Repository root path.")]
SourceOption = Annotated[
    str | None, typer.Option("--source", "-s", help="Use an ingested external source (cognoia ingest) instead.")
]


def _resolve_root(path: Path, source: str | None = None) -> Path:
    """The project at `path`, or the tree of an ingested source (its data lives elsewhere)."""
    if source:
        try:
            return open_source(source).root_path.resolve()
        except SourceError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
    return path.resolve()


@app.command()
def init(
    path: RepoPathOption = Path("."),
    no_vec: Annotated[
        bool, typer.Option("--no-vec", help="Use FTS5-only light mode without vector extensions.")
    ] = False,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Operating mode: standard | light | team (default: standard)."),
    ] = None,
    dim: Annotated[
        int | None,
        typer.Option("--dim", help="Dense embedding dimension (default: 1024 for BGE-M3)."),
    ] = None,
    agent: Annotated[
        str,
        typer.Option(
            "--agent",
            help=f"Agent to configure on first run: {', '.join(SUPPORTED_AGENTS)} | none.",
        ),
    ] = "claudecode",
    git_hooks: Annotated[
        bool, typer.Option("--git-hooks/--no-git-hooks", help="Install Git hooks that keep the index fresh.")
    ] = True,
) -> None:
    """Set up Cognoia in this project, or bring an existing setup up to date.

    Indexes the code, configures the agent (skill, MCP server, hooks) and Git hooks, then
    prints what is ready and what only you can do. Re-running is safe: config and memories
    are kept, the index is updated, and skills/hooks are refreshed to this version.
    """
    root = _resolve_root(path)
    already = config_path(root).exists()
    cfg = load_config(root) if already else CognoiaConfig()
    before = (cfg.mode, cfg.use_vec, cfg.embedding_dim)

    if no_vec:
        cfg.mode, cfg.use_vec = "light", False
    elif mode is not None:
        cfg.mode, cfg.use_vec = mode, mode != "light"
    if dim is not None:
        cfg.embedding_dim = dim

    changed = [
        f"{name}: {old} -> {new}"
        for name, old, new in zip(
            ("mode", "use_vec", "embedding_dim"),
            before,
            (cfg.mode, cfg.use_vec, cfg.embedding_dim),
            strict=True,
        )
        if old != new
    ]
    save_config(root, cfg)
    ensure_gitignore_entries(root)

    # A full rebuild is only needed on first run or when the vector setup changed
    # (an outdated index format is detected and rebuilt by the indexer itself).
    full = not already or bool(changed)
    summary = index_repository(root, full=full, enable_vec=cfg.vec_enabled, cfg=cfg)
    stats = (
        f"branch [bold]{summary.branch}[/bold] (mode={cfg.mode}, files={summary.files_indexed}, "
        f"nodes={summary.nodes_total}, edges={summary.edges_total})"
    )
    if not already:
        console.print(f"[green]Initialized Cognoia[/green] on {stats}.")
    else:
        console.print("[yellow]Cognoia is already initialized in this project: updating it.[/yellow]")
        console.print(
            "  Config kept"
            + (f", changed: {'; '.join(changed)}" if changed else " unchanged")
            + "; memories kept."
        )
        kind = "full rebuild" if full or summary.rebuilt_for_new_format else "incremental"
        why = " (index format changed in this version)" if summary.rebuilt_for_new_format else ""
        console.print(f"[green]Index updated[/green] ({kind}{why}) on {stats}.")

    wanted = None if agent == "none" else agent
    if wanted and wanted not in SUPPORTED_AGENTS:
        console.print(f"[red]Unknown agent '{agent}'. Choose from: {', '.join(SUPPORTED_AGENTS)} | none[/red]")
        raise typer.Exit(1)
    # First run: configure the requested agent. Re-run: refresh the agents already set up
    # (new skill/hook versions), adding the requested one only if none is configured yet.
    configure_agents(root, wanted if not configured_agents(root) else None)
    hooks_ok: bool | None = None
    if git_hooks:
        hooks_ok = _install_git_hooks_quietly(root)
    with CognoiaDB(root, enable_vec=False) as db:
        _, unverified = split_by_trust(db, db.list_memories(statuses=["active", "stale", "needs_review"]))
        profile = project_profile(db, summary.branch)

    console.print("\n[bold]Status[/bold]")
    for step in checklist(
        root,
        agents=configured_agents(root),
        git_hooks=hooks_ok,
        vec_enabled=cfg.vec_enabled,
        nodes=summary.nodes_total,
        unverified=len(unverified),
        profile=profile,
        vec_backend=resolve_backend(cfg),
    ):
        mark = "[green]✓[/green]" if step.done else "[yellow]![/yellow]"
        console.print(f" {mark} {escape(step.text)}")


def _install_git_hooks_quietly(root: Path) -> bool | None:
    """Install Git hooks; None when this is not a Git repository."""
    try:
        install_git_hooks(root)
    except Exception:  # noqa: BLE001 - not a git repo (or hooks dir not writable)
        return None
    return True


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
        + (f" vectors_reused={summary.vectors_reused}" if summary.vectors_reused else "")
    )
    if summary.stale_triggered or summary.needs_review_triggered:
        console.print(
            f"[yellow]Staleness alerts:[/yellow] stale={summary.stale_triggered}, "
            f"needs_review={summary.needs_review_triggered}. Run `cognoia stale` to inspect."
        )
    if not no_vec and cfg.vec_enabled and resolve_backend(cfg) is None:
        console.print(
            "[yellow]No vectors:[/yellow] semantic search is on in the config, but no embedding "
            f"backend is installed, so search is text-only (FTS5). Install one: {escape(EMBED_INSTALL_HINT)}; "
            "the next `cognoia index` then encodes what is missing."
        )


def _print_source_summary(name: str, summary: IndexSummary) -> None:
    console.print(
        f"[green]Source[/green] [bold]{name}[/bold]: indexed={summary.files_indexed} "
        f"skipped={summary.files_skipped} deleted={summary.files_deleted} "
        f"nodes={summary.nodes_total} edges={summary.edges_total}"
    )


@app.command()
def ingest(
    origin: Annotated[str, typer.Argument(help="Folder, git URL, gitingest .txt dump or any large file.")],
    name: Annotated[str | None, typer.Option("--name", "-n", help="Source name (default: from the origin).")] = None,
    vec: Annotated[
        list[str] | None,
        typer.Option("--vec", help="Also add vectors for this folder of the source ('.' = all); repeatable."),
    ] = None,
    full: Annotated[bool, typer.Option("--full", help="Rebuild the source's graph from scratch.")] = False,
) -> None:
    """Turn an external repository, folder, gitingest dump or large file into its own graph.

    Kept apart from the project's graph, under ~/.local/share/cognoia/sources/<name>/. Query it
    with `--source <name>` here or `source=<name>` in the MCP tools. Only the graph and full-text
    search are built; vectors are added per folder with --vec or `cognoia sources vec`.
    """
    try:
        src = prepare_source(origin, name)
    except SourceError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(f"[dim]{src.kind}: {src.origin} → {src.root}[/dim]")
    _print_source_summary(src.name, index_source(src, full=full))
    for folder in [*src.vec_folders, *(vec or [])]:
        _embed_folder(src, folder)


def _embed_folder(src: Source, folder: str) -> None:
    label = folder if folder not in ("", ".") else "(all)"

    def progress(done: int, total: int) -> None:
        console.print(f"[dim]  {label}: {done}/{total} encoded[/dim]")

    try:
        res = embed_source_folder(src, "" if folder == "." else folder, on_chunk=progress)
    except (SourceError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(
        f"[green]Vectors[/green] {src.name}/{label}: {res['with_vectors']}/{res['symbols']} symbols "
        f"(encoded {res['encoded']}, reused {res['reused']})"
    )


sources_app = typer.Typer(help="List, update, add vectors to or remove ingested external sources.")
app.add_typer(sources_app, name="sources")


@sources_app.command("list")
def sources_list() -> None:
    """Show every ingested source with its origin, size and folders that have vectors."""
    rows = list_sources()
    if not rows:
        console.print("[dim]No sources yet. Add one with `cognoia ingest <folder|git URL|file>`.[/dim]")
        return
    table = Table(title="Cognoia sources")
    for col in ("Name", "Kind", "Origin", "Nodes", "Vectors in"):
        table.add_column(col)
    for src in rows:
        nodes = "?"
        try:
            root = open_source(src.name).root_path
            with CognoiaDB(root, config=load_config(root), enable_vec=False) as db:
                nodes = str(db.stats(branch=get_git_context(root).branch)["nodes"])
        except (SourceError, OSError, KeyError):
            nodes = "tree missing"
        folders = ", ".join(f or "(all)" for f in src.vec_folders) or "-"
        table.add_row(src.name, src.kind, src.origin, nodes, folders)
    console.print(table)


@sources_app.command("update")
def sources_update(
    name: Annotated[str, typer.Argument(help="Source name.")],
    full: Annotated[bool, typer.Option("--full", help="Rebuild the graph from scratch.")] = False,
) -> None:
    """Fetch the origin again (clone, dump or file; a folder is read in place) and re-index."""
    try:
        src = prepare_source(load_source(name).origin, name)
    except SourceError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    _print_source_summary(src.name, index_source(src, full=full))
    for folder in src.vec_folders:
        _embed_folder(src, folder or ".")


@sources_app.command("vec")
def sources_vec(
    name: Annotated[str, typer.Argument(help="Source name.")],
    folder: Annotated[str, typer.Argument(help="Folder inside the source ('.' = the whole source).")] = ".",
) -> None:
    """Add vectors (search by meaning) for one folder, at low CPU priority; stop and rerun to resume."""
    try:
        src = open_source(name)
    except SourceError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    _embed_folder(src, folder)


@sources_app.command("remove")
def sources_remove(name: Annotated[str, typer.Argument(help="Source name.")]) -> None:
    """Delete a source's graph and data (and its clone; a folder given by path is left untouched)."""
    try:
        src = remove_source(name)
    except SourceError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(f"[green]Removed source[/green] {src.name}")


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
    source: SourceOption = None,
) -> None:
    """Hybrid search across code symbols and versioned memories."""
    root = _resolve_root(path, source)
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    use_vec = False if no_vec else cfg.vec_enabled
    embedder = get_embedder(cfg) if use_vec else None

    with CognoiaDB(root, config=cfg, enable_vec=use_vec) as db:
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

        table = Table(title=f"Cognoia Query [{res.confidence}] ({git_ctx.branch})")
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
def digest(
    files: Annotated[list[Path], typer.Argument(help="Files to bring into the graph (PDF, Markdown, text, code...).")],
    copy_to: Annotated[
        str, typer.Option("--copy-to", help="Folder (inside the repo) for files that come from outside it.")
    ] = "docs/inputs",
    path: RepoPathOption = Path("."),
) -> None:
    """Index large documents now, in chunks, so agents fetch only the relevant part (ADR-044)."""
    from cognoia.ast_engine.digest import digest_file

    root = _resolve_root(path)
    failed = False
    for f in files:
        rep = digest_file(root, f, copy_to=copy_to)
        where = rep.rel_path or rep.source
        if rep.copied:
            console.print(f"[dim]copied {rep.source} -> {rep.rel_path}[/dim]")
        if rep.chunks:
            pages = f", {rep.pages} pages" if rep.pages else ""
            empty = f" ({rep.empty_pages} without text)" if rep.empty_pages else ""
            console.print(
                f"[green]{where}[/green]: {rep.chunks} chunks{pages}{empty}, ~{rep.tokens:,} tokens, "
                f"{rep.linked_symbols} code symbols linked"
            )
            for cid, title in rep.outline:
                console.print(f"  [cyan]{cid}[/cyan]  {title}")
        if rep.problem:
            failed = failed or not rep.chunks
            console.print(f"[yellow]{where}: {rep.problem}[/yellow]")
    if not failed:
        console.print(
            "[dim]Agents: query_brain finds the chunks; inspect_context(<id>) returns one chunk's text.[/dim]"
        )
    raise typer.Exit(code=1 if failed else 0)


@app.command()
def remember(
    title: Annotated[str, typer.Option("--title", "-t", help="Short summary title.")],
    body: Annotated[str, typer.Option("--body", "-b", help="Free-form content (optional with protocol fields).")] = "",
    what: Annotated[str | None, typer.Option("--what", help="Protocol: what was done.")] = None,
    why: Annotated[str | None, typer.Option("--why", help="Protocol: why it was needed.")] = None,
    where: Annotated[str | None, typer.Option("--where", help="Protocol: where in the code.")] = None,
    learned: Annotated[str | None, typer.Option("--learned", help="Protocol: the reusable lesson.")] = None,
    rejected: Annotated[
        str | None, typer.Option("--rejected", help="Optional: alternative discarded and why.")
    ] = None,
    topic: Annotated[
        str | None, typer.Option("--topic", help="Stable topic key, e.g. architecture/auth-model.")
    ] = None,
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
    """Store a memory (Memory Protocol: --what/--why/--where/--learned) anchored to code."""
    if any((what, why, where, learned, rejected)):
        structured = build_protocol_body(what, why, where, learned, rejected)
        body = f"{structured}\n\n{body.strip()}" if body.strip() else structured
    if not body.strip():
        raise typer.BadParameter("Provide --body or the protocol fields --what/--why/--where/--learned.")
    root = _resolve_root(path)
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    embedder = get_embedder(cfg)
    target_kind = "file" if scope == "module" else "node"

    with CognoiaDB(root, config=cfg, enable_vec=cfg.vec_enabled) as db:
        anchor_ids, unknown = resolve_anchors(db, git_ctx.branch, target or [], scope=scope)
        links = [{"target_id": t, "target_kind": target_kind, "relation": relation} for t in anchor_ids]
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
                supersedes_id=supersedes,
                embedder=embedder,
                topic_key=topic,
                author=memory_author(),
            )
        except SecretDetectedError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
        stored = db.get_memory(mem_id)
    console.print(
        f"[green]Stored memory[/green] id=[bold]{mem_id}[/bold] scope={scope} targets={len(links)}"
        + (f" topic={stored.topic_key} v{stored.version}" if stored and stored.topic_key else "")
    )
    gaps = protocol_gaps(body, kind)
    if gaps:
        console.print(f"[yellow]Memory Protocol: missing {', '.join(gaps)}.[/yellow]")
    if unknown:
        console.print(f"[yellow]Anchors not found in the current graph (will never go stale): {unknown}[/yellow]")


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
    with CognoiaDB(root, enable_vec=False) as db:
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
    source: SourceOption = None,
) -> None:
    """Show graph size, hub nodes, memory counts, and estimated token savings."""
    root = _resolve_root(path, source)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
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


_STATUS_STYLE = {"ok": "[green]ok[/green]", "warn": "[yellow]warn[/yellow]", "error": "[red]error[/red]"}


def _print_health(health: dict) -> None:
    tbl = Table(title=f"Health check — overall: {health['status'].upper()}")
    tbl.add_column("Check", style="cyan")
    tbl.add_column("Status")
    tbl.add_column("Detail")
    tbl.add_column("Fix", style="dim")
    for c in health["checks"]:
        tbl.add_row(c["name"], _STATUS_STYLE[c["status"]], c["detail"], c.get("fix", ""))
    console.print(tbl)
    for line in health["fixed"]:
        console.print(f"[green]fixed:[/green] {line}")
    for c in health["checks"]:
        for item in (c.get("items") or [])[:5]:
            if c["status"] != "ok":
                console.print(f"  [dim]{c['name']}[/dim] {json.dumps(item, ensure_ascii=False)}")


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
    fix: Annotated[
        bool, typer.Option("--fix", help="Apply safe repairs (FTS drift, anchors from other branches).")
    ] = False,
    health_only: Annotated[
        bool, typer.Option("--health", help="Only run the operational health check.")
    ] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Health check (integrity, schema, FTS5, orphans) + graph diagnostics (cycles, hubs)."""
    root = _resolve_root(path)
    git_ctx = get_git_context(root)
    health = run_health_check(root, fix=fix)
    report: dict = {}
    if not health_only:
        with CognoiaDB(root, enable_vec=False) as db:
            report = analyze_graph_diagnostics(
                db,
                git_ctx.branch,
                top_k=top,
                include_inferred_cycles=include_inferred,
            )

    if json_output:
        typer.echo(json.dumps({**report, "health": health}, indent=2, ensure_ascii=False))
        return

    _print_health(health)
    if health_only:
        if health["status"] == "error":
            raise typer.Exit(code=1)
        return

    s = report["summary"]
    console.print(
        f"[bold]Cognoia Diagnostics[/bold] branch={s_branch} "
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

    if report.get("unused_symbols"):
        un_tbl = Table(title="Possibly Unused Functions/Classes (review before deleting)")
        un_tbl.add_column("Kind")
        un_tbl.add_column("Symbol", style="cyan")
        un_tbl.add_column("Location")
        for u in report["unused_symbols"]:
            un_tbl.add_row(u["kind"], u["name"], f"{u['file_path']}:{u['start_line']}")
        console.print(un_tbl)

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
    keep_alive: Annotated[
        bool,
        typer.Option("--keep-alive", help="Keep serving after the browser tab is closed (stop with Ctrl+C)."),
    ] = False,
    export: Annotated[
        Path | None,
        typer.Option("--export", "-o", help="Export static graph image (.svg or standalone .html) instead of serving."),
    ] = None,
    path: RepoPathOption = Path("."),
    source: SourceOption = None,
) -> None:
    """Launch local web viewer or export a static `.svg`/`.html` graph."""
    root = _resolve_root(path, source)
    if export is not None:
        out = export_graph_file(root, export)
        console.print(f"[green]Exported graph[/green] to {out}")
        return
    console.print(f"[green]Serving Cognoia viewer[/green] at http://127.0.0.1:{port}/")
    console.print(
        "[dim]Press Ctrl+C to stop.[/dim]"
        if keep_alive
        else "[dim]Stops by itself 30 s after you close the browser tab (or press Ctrl+C).[/dim]"
    )
    serve_viewer(root, port=port, open_browser=not no_open, auto_stop=not keep_alive)
    console.print("Cognoia viewer stopped.")


@app.command()
def diagram(
    mermaid: Annotated[bool, typer.Option("--mermaid", help="Print a Mermaid flowchart.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the full architecture as JSON.")] = False,
    files: Annotated[
        bool, typer.Option("--files", help="Mermaid: one arrow per pair of files instead of per pair of folders.")
    ] = False,
    tests: Annotated[bool, typer.Option("--tests", help="Include test files.")] = False,
    data: Annotated[
        bool,
        typer.Option("--data", help="Data and AI instead: tables, text/vector indexes, AI models and their paths."),
    ] = False,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write to a file; .md wraps the Mermaid in a code fence.")
    ] = None,
    path: RepoPathOption = Path("."),
    source: SourceOption = None,
) -> None:
    """Architecture without tokens: folders in layers, their links, cycles and layer violations (ADR-046).

    With --data: tables, text and vector indexes, AI models and libraries, and which code
    reads or writes them (ADR-050)."""
    from cognoia.ast_engine.architecture import architecture_summary, build_architecture, to_mermaid

    root = _resolve_root(path, source)
    git_ctx = get_git_context(root)
    if data:
        _diagram_data(root, git_ctx.branch, mermaid=mermaid, json_output=json_output, tests=tests, output=output)
        return
    with CognoiaDB(root, enable_vec=False) as db:
        arch = build_architecture(db, git_ctx.branch, root, include_tests=tests)
    if json_output:
        text = json.dumps(arch, indent=2, ensure_ascii=False) + "\n"
    elif mermaid or (output is not None and output.suffix.lower() in (".md", ".mmd")):
        text = to_mermaid(arch, files=files)
        if output is not None and output.suffix.lower() == ".md":
            text = f"# Architecture ({git_ctx.branch})\n\n```mermaid\n{text}```\n"
    else:
        text = _architecture_text(architecture_summary(arch))
    if output is None:
        typer.echo(text, nl=False)
        return
    output.write_text(text, encoding="utf-8")
    console.print(f"[green]Wrote[/green] {output}")


@app.command()
def impact(
    base: Annotated[str, typer.Option("--base", "-b", help="Compare the working tree with this git ref.")] = "HEAD",
    depth: Annotated[int, typer.Option("--depth", "-d", help="How many dependency steps to follow (1-6).")] = 3,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """What your uncommitted changes touch: changed symbols and who depends on them (ADR-059).

    Compares the working tree (untracked files included) with --base, finds the symbols whose
    lines changed, then follows calls, imports, inheritance and table reads backwards."""
    from cognoia.ast_engine.impact import diff_impact

    root = _resolve_root(path)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
        result = diff_impact(db, git_ctx.branch, root, base=base, max_depth=max(1, min(depth, 6)))
    if json_output:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if not result["available"]:
        console.print(f"[red]No impact:[/red] {result['reason']} ({base})")
        raise typer.Exit(1)
    c = result["counts"]
    console.print(
        f"Against [bold]{base}[/bold]: files={c['files']} changed symbols={c['changed']} "
        f"impacted={c['impacted']} (tests: {c['tests']}) by depth={c['by_depth']}"
    )
    if result["unindexed_files"]:
        console.print(f"[yellow]Not in the graph (run cognoia index):[/yellow] {', '.join(result['unindexed_files'][:10])}")
    for title, rows in (("Changed", result["changed"]), ("Impacted", result["impacted"])):
        if not rows:
            continue
        table = Table(title=title)
        table.add_column("Depth")
        table.add_column("Symbol", style="cyan")
        table.add_column("Kind")
        table.add_column("Where")
        table.add_column("Via")
        for r in rows[:60]:
            via = f"{r.get('edge_type', '')} {r.get('via', '').rsplit('::', 1)[-1]}".strip()
            table.add_row(str(r["depth"]), r["name"], r["kind"], f"{r['file_path']}:{r['start_line']}", via)
        console.print(table)


@app.command()
def tour(
    limit: Annotated[int, typer.Option("--limit", "-n", help="Number of steps (3-30).")] = 12,
    json_output: Annotated[bool, typer.Option("--json", help="Print the tour as JSON.")] = False,
    path: RepoPathOption = Path("."),
    source: SourceOption = None,
) -> None:
    """Guided tour: the symbols to read first, in order, each with why it matters (ADR-061).

    Chosen from the graph alone: entry points, the center of each large group of symbols that
    work together, the most used symbols and tables. Ordered from the entry points inwards."""
    from cognoia.ast_engine.tour import build_tour

    root = _resolve_root(path, source)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
        result = build_tour(db, git_ctx.branch, root, limit=max(3, min(limit, 30)))
    if json_output:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if not result["steps"]:
        console.print("[yellow]No tour: the graph has no symbols yet (run cognoia index).[/yellow]")
        return
    console.print(f"[bold]Guided tour[/bold] of {result['total_symbols']} symbols on {git_ctx.branch}:")
    for s in result["steps"]:
        console.print(f"\n[bold cyan]{s['step']}. {s['name']}[/bold cyan] ({s['kind']}) {s['file_path']}:{s['start_line']}")
        console.print(f"   {s['reason']}")
        if s["file_summary"]:
            console.print(f"   [dim]{s['file_summary']}[/dim]")


def _diagram_data(
    root: Path, branch: str, *, mermaid: bool, json_output: bool, tests: bool, output: Path | None
) -> None:
    from cognoia.ast_engine.data_view import build_data_view, data_summary, data_to_mermaid

    with CognoiaDB(root, enable_vec=False) as db:
        view = build_data_view(db, branch, root, include_tests=tests)
    if json_output:
        text = json.dumps(view, indent=2, ensure_ascii=False) + "\n"
    elif mermaid or (output is not None and output.suffix.lower() in (".md", ".mmd")):
        text = data_to_mermaid(view)
        if output is not None and output.suffix.lower() == ".md":
            text = f"# Data and AI ({branch})\n\n```mermaid\n{text}```\n"
    else:
        text = _data_text(data_summary(view, limit=200))
    if output is None:
        typer.echo(text, nl=False)
        return
    output.write_text(text, encoding="utf-8")
    console.print(f"[green]Wrote[/green] {output}")


def _data_text(s: dict) -> str:
    t = s["totals"]
    lines = [
        (
            f"Branch {s['branch']}: {t['vector']} vector indexes, {t['text_index']} text indexes, "
            f"{t['relational']} tables, {t['models']} AI models, {t['libraries']} libraries in {t['files']} files"
        )
    ]
    for title, key in (
        ("Vector indexes", "vector_stores"),
        ("Text indexes", "text_indexes"),
        ("Tables", "tables"),
        ("AI models", "models"),
        ("Libraries", "libraries"),
        ("Paths from a model to an index", "flows"),
    ):
        if s[key]:
            lines += ["", f"{title}:"] + [f"  {x}" for x in s[key]]
    lines += ["", f"Not visible: {s['not_visible']}."]
    return "\n".join(lines) + "\n"


def _architecture_text(s: dict) -> str:
    t = s["totals"]
    lines = [
        (
            f"Branch {s['branch']}: {t['modules']} {'files' if s['level'] == 'file' else 'folders'}, "
            f"{t['edges']} links, {t['cycle_edges']} in cycles"
        ),
        "",
        "Layers (top uses bottom):",
    ]
    lines += [f"  {i}. {', '.join(band)}" for i, band in enumerate(s["layers_top_down"])]
    lines += ["", "Folders:"]
    for folder, mods in s["folders"].items():
        lines.append(f"  {folder}")
        lines += [f"    {m}" for m in mods]
    if s["folder_links"]:
        lines += ["", "Folder links (weight = calls, imports, queries):"]
        lines += [f"  {x}" for x in s["folder_links"]]
    d = s["diagnostics"]
    problems: list[str] = []
    for c in d["cycles"]:
        cut = ", ".join(f"{e['src']} -> {e['dst']}" for e in c["cut"])
        problems.append(f"cycle: {' <-> '.join(c['modules'])}" + (f" (cut: {cut})" if cut else ""))
    for v in d["layer_violations"]:
        problems.append(
            f"layer violation: {v['src']} (layer {v['src_layer']}) -> {v['dst']} (layer {v['dst_layer']}), {v['weight']}x"
        )
    for u in d["unstable_dependencies"]:
        problems.append(
            f"stable depends on unstable: {u['src']} (I={u['src_instability']}) -> {u['dst']} (I={u['dst_instability']})"
        )
    for m in d["large_modules"]:
        problems.append(f"large: {m['module']} ({m['symbols']} symbols, used by {m['fan_in']}, uses {m['fan_out']})")
    lines += ["", "To review:" if problems else "Nothing to review."]
    lines += [f"  - {p}" for p in problems]
    return "\n".join(lines) + "\n"


@sync_app.command("export")
def sync_export(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Output JSONL path.")] = None,
    fmt: Annotated[
        str, typer.Option("--format", help="jsonl (readable, one file) | chunks (append-only gzip).")
    ] = "jsonl",
    path: RepoPathOption = Path("."),
) -> None:
    """Export memories to `.cognoia/memories.jsonl` or a new chunk in `.cognoia/chunks/`."""
    root = _resolve_root(path)
    if fmt == "chunks":
        with CognoiaDB(root, enable_vec=False) as db:
            res = export_chunks(db, file or memory_chunks_dir(root))
        if res["written"] is None:
            console.print("[green]No changes[/green] since the last chunk.")
        else:
            console.print(
                f"[green]Wrote chunk[/green] {res['written']} ({res['records']} records, "
                f"{res['chunks']} chunks total)"
            )
        return
    if fmt != "jsonl":
        raise typer.BadParameter("--format must be jsonl or chunks")
    out_path = file or memories_jsonl_path(root)
    with CognoiaDB(root, enable_vec=False) as db:
        count = export_memories(db, out_path)
    console.print(f"[green]Exported {count} memories[/green] to {out_path}")


@sync_app.command("import")
def sync_import(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Input JSONL path.")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Import memories from `.cognoia/memories.jsonl` and/or `.cognoia/chunks/`."""
    root = _resolve_root(path)
    chunks = memory_chunks_dir(root)
    if file is None and chunks.is_dir():
        with CognoiaDB(root, enable_vec=False) as db:
            c = import_chunks(db, chunks)
        console.print(
            f"[green]Chunks:[/green] imported {c['imported']}, updated {c['updated']}, "
            f"skipped {c['skipped']}"
            + (f", [red]blocked {c['blocked']} containing secrets[/red]" if c["blocked"] else "")
        )
    in_path = file or memories_jsonl_path(root)
    if file is None and not in_path.exists():
        return
    with CognoiaDB(root, enable_vec=False) as db:
        imported, skipped = import_memories(db, in_path)
    console.print(
        f"[green]Imported {imported}[/green], skipped {skipped} existing or secret-bearing memories "
        f"from {in_path}"
    )
    console.print(
        "[yellow]Imported memories stay unverified (not injected into agents) until you "
        "review them: cognoia memory review[/yellow]"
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
    """Remove Cognoia blocks from git hooks."""
    root = _resolve_root(path)
    removed = uninstall_git_hooks(root)
    console.print(f"[yellow]Updated/removed {len(removed)} git hooks.[/yellow]")


BACKUP_FILE = "cognoia-memories-backup.jsonl"


@app.command()
def uninstall(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
    keep_data: Annotated[
        bool, typer.Option("--keep-data", help="Keep the `.cognoia/` folder (graph and memories).")
    ] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Remove Cognoia from this project: agent configs, git hooks, .gitignore lines and `.cognoia/`.

    Memories are first exported to `cognoia-memories-backup.jsonl` in the project root.
    Your source code is never touched.
    """
    root = _resolve_root(path)
    data_dir = cognoia_dir(root)
    remove_data = data_dir.is_dir() and not keep_data

    console.print(f"[bold]Removing Cognoia from[/bold] {root}")
    console.print("  - skill, MCP server and hooks of every agent (keeps your own entries)")
    console.print("  - Cognoia blocks in git hooks and `.cognoia/` lines in .gitignore")
    if remove_data:
        console.print(f"  - folder {data_dir.name}/ (memories backed up to {BACKUP_FILE} first)")
    if not yes and not typer.confirm("Continue?", default=False):
        raise typer.Exit(1)

    if remove_data and (data_dir / "memory.db").is_file():
        backup = root / BACKUP_FILE
        with CognoiaDB(root, enable_vec=False) as db:
            count = export_memories(db, backup)
        if count:
            console.print(f"[green]Backed up {count} memories to {BACKUP_FILE}[/green]")
        else:
            backup.unlink(missing_ok=True)

    done = remove_agent_config(root)
    try:
        if uninstall_git_hooks(root):
            done.append("removed Cognoia blocks from git hooks")
    except Exception as exc:  # noqa: BLE001 - e.g. not a git repository
        console.print(f"[dim]git hooks skipped: {exc}[/dim]")
    if remove_gitignore_entries(root):
        done.append("removed .cognoia/ lines from .gitignore")
    if remove_data:
        shutil.rmtree(data_dir)
        done.append(f"removed {data_dir.name}/")

    for item in done:
        console.print(f"  [yellow]✓[/yellow] {item}")
    if not done:
        console.print("[dim]Nothing to remove.[/dim]")
    console.print(
        "Open a new agent session to unload Cognoia. "
        "To remove the command from this machine: [bold]uv tool uninstall cognoia[/bold]"
    )


@eval_app.command("run")
def eval_run(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Eval set (default .cognoia/eval.jsonl).")] = None,
    limit: Annotated[int, typer.Option("--limit", "-k", help="Results per query (k).")] = 6,
    modes: Annotated[str, typer.Option("--modes", help=f"Comma list of: {', '.join(MODES)}.")] = ",".join(MODES),
    show_misses: Annotated[bool, typer.Option("--misses", help="List the questions each mode missed.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print machine-readable results.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Compare lexical, hybrid and reranked retrieval on questions with known answers."""
    root = _resolve_root(path)
    cases = load_cases(file or eval_path(root))
    if not cases:
        console.print(
            "No eval cases yet. Add one with: [bold]cognoia eval add \"question\" --expect <id or title part>[/bold]"
        )
        raise typer.Exit(1)
    cfg = load_config(root)
    wanted = tuple(m.strip() for m in modes.split(",") if m.strip())
    embedder = get_embedder(cfg) if cfg.vec_enabled and any(m != "fts" for m in wanted) else None
    git_ctx = get_git_context(root)
    with CognoiaDB(root, config=cfg, enable_vec=cfg.vec_enabled) as db:
        results = run_eval(db, cases, branch=git_ctx.branch, embedder=embedder, modes=wanted, limit=limit)

    if as_json:
        print(json.dumps([r.__dict__ for r in results], ensure_ascii=False, indent=2))
        return
    tbl = Table(title=f"Retrieval eval · {len(cases)} questions · k={limit} · branch {git_ctx.branch}")
    for col in ("Mode", "hit@1", "hit@3", f"hit@{limit}", "MRR", "avg ms"):
        tbl.add_column(col, justify="left" if col == "Mode" else "right")
    for r in results:
        tbl.add_row(r.mode, f"{r.hit1:.0%}", f"{r.hit3:.0%}", f"{r.hitk:.0%}", f"{r.mrr:.2f}", f"{r.avg_ms:.0f}")
    console.print(tbl)
    if not embedder and any(m != "fts" for m in wanted):
        console.print("[dim]Vector modes skipped: vector search is off (mode=light) or BGE-M3 is not installed.[/dim]")
    if show_misses:
        for r in results:
            for q in r.misses:
                console.print(f"  [red]{r.mode} missed:[/red] {q}")


@eval_app.command("add")
def eval_add(
    query: Annotated[str, typer.Argument(help="The question, as an agent or person would ask it.")],
    expect: Annotated[list[str], typer.Option("--expect", "-e", help="Part of the id or title of a correct result.")],
    scope: Annotated[str, typer.Option("--scope", help="all | code | memory")] = "all",
    file: Annotated[Path | None, typer.Option("--file", "-f")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Add a question with its expected answer(s) to the eval set."""
    root = _resolve_root(path)
    target = file or eval_path(root)
    add_case(target, EvalCase(query=query, expect=expect, scope=scope))
    console.print(f"[green]Added[/green] to {target} ({len(load_cases(target))} questions).")


@eval_app.command("generate")
def eval_generate(
    code: Annotated[int, typer.Option("--code", "-n", help="Questions about code symbols.")] = 60,
    memories: Annotated[int, typer.Option("--memories", "-m", help="Questions answered by memories.")] = 20,
    model: Annotated[str, typer.Option("--model", help="Ollama model that writes the questions.")] = "qwen3.5:4b",
    lang: Annotated[str, typer.Option("--lang", help="pt | en")] = "pt",
    seed: Annotated[int, typer.Option("--seed", help="Sample order; same seed, same targets.")] = 0,
    out: Annotated[
        Path | None, typer.Option("--out", "-o", help="Default .cognoia/eval.generated.jsonl.")
    ] = None,
    append: Annotated[bool, typer.Option("--append", help="Add to the file, skipping targets already in it.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Write eval questions from this project's code and memories with a local LLM (Ollama).

    Kept apart from the hand-written eval.jsonl; run it with: cognoia eval run -f <file>.
    """
    from cognoia.memory_engine.eval_gen import (
        LLMUnavailable,
        code_targets,
        generate_cases,
        memory_targets,
        ollama_ask,
        write_cases,
    )

    root = _resolve_root(path)
    target = out or (eval_path(root).with_name("eval.generated.jsonl"))
    skip: set[str] = set()
    if append and target.exists():
        skip = {e for c in load_cases(target) for e in c.expect}
    cfg = load_config(root)
    git_ctx = get_git_context(root)

    def ask(prompt: str) -> str:
        return ollama_ask(model, prompt)

    def report(case: EvalCase | None, t: object) -> None:
        if case is None:
            console.print(f"  [dim]skipped (leaked a name): {getattr(t, 'expect', '')}[/dim]")
        else:
            console.print(f"  [green]+[/green] {case.query}  [dim]→ {case.expect[0]}[/dim]")

    cases: list[EvalCase] = []
    try:
        with CognoiaDB(root, config=cfg, enable_vec=False) as db:
            if code > 0:
                cases += generate_cases(
                    code_targets(db, root, git_ctx.branch, seed=seed), code, ask=ask, lang=lang, skip=skip, on_case=report
                )
            if memories > 0:
                cases += generate_cases(
                    memory_targets(db, seed=seed), memories, ask=ask, lang=lang, skip=skip, on_case=report
                )
    except LLMUnavailable as exc:
        console.print(f"[red]{exc}[/red]\nStart Ollama (ollama serve) and pull the model: ollama pull {model}")
        raise typer.Exit(1) from exc
    write_cases(
        target,
        cases,
        source=f"llm:{model}",
        append=append,
        header=f"Generated by cognoia eval generate (model {model}, lang {lang}, seed {seed}). Run: cognoia eval run -f {target.name}",
    )
    console.print(f"[green]Wrote[/green] {len(cases)} questions to {target} ({len(load_cases(target))} in the file).")


if __name__ == "__main__":
    app()


# ---------------------------------------------------------------------------
# memory: topics, suggest, compare, judge, handoff
# ---------------------------------------------------------------------------
@memory_app.command("topics")
def memory_topics(path: RepoPathOption = Path(".")) -> None:
    """List topic keys with live/total versions."""
    with CognoiaDB(_resolve_root(path), enable_vec=False) as db:
        topics = db.list_topics()
    if not topics:
        console.print("No topics yet. Use `remember --topic area/subject`.")
        return
    tbl = Table(title="Memory topics")
    for col in ("topic_key", "live", "total", "latest title"):
        tbl.add_column(col)
    for t in topics:
        style = "yellow" if t["live"] > 1 else None
        tbl.add_row(t["topic_key"], str(t["live"]), str(t["total"]), t["title"] or "", style=style)
    console.print(tbl)


@memory_app.command("suggest-topic")
def memory_suggest_topic(
    title: Annotated[str, typer.Argument(help="Memory title or subject.")],
    kind: Annotated[str, typer.Option("--kind", "-k")] = "decision",
    target: Annotated[list[str] | None, typer.Option("--target")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Suggest a topic_key, reusing an existing topic when one is close enough."""
    with CognoiaDB(_resolve_root(path), enable_vec=False) as db:
        res = suggest_topic_key(db, title, kind=kind, targets=target)
    console.print(f"[bold]Recommended:[/bold] {res['recommended']}  ({res['hint']})")
    for m in res["matches"]:
        console.print(f"  {m['score']:.2f}  {m['topic_key']}  — {m['title']}")


@memory_app.command("compare")
def memory_compare(
    a: Annotated[str, typer.Argument(help="Memory ID A.")],
    b: Annotated[str, typer.Argument(help="Memory ID B.")],
    path: RepoPathOption = Path("."),
) -> None:
    """Compare two memories and recommend a curation verdict."""
    with CognoiaDB(_resolve_root(path), enable_vec=False) as db:
        typer.echo(json.dumps(compare_memories(db, a, b), indent=2, ensure_ascii=False))


@memory_app.command("judge")
def memory_judge(
    winner: Annotated[str, typer.Argument(help="Memory that stays current.")],
    loser: Annotated[str, typer.Argument(help="Memory being judged against it.")],
    verdict: Annotated[str, typer.Option("--verdict", "-v", help=" | ".join(JUDGE_VERDICTS))],
    topic: Annotated[str | None, typer.Option("--topic")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Apply a verdict: supersedes | duplicate | related | unrelated."""
    with CognoiaDB(_resolve_root(path), enable_vec=False) as db:
        res = judge_memories(db, winner, loser, verdict, topic_key=topic)
    if "error" in res:
        raise typer.BadParameter(res["error"])
    for change in res["changes"] or ["no changes"]:
        console.print(f"[green]{change}[/green]")


@memory_app.command("handoff")
def memory_handoff(
    goal: Annotated[str | None, typer.Option("--goal", help="Session goal (omit to show the latest).")] = None,
    discovery: Annotated[list[str] | None, typer.Option("--discovery")] = None,
    done: Annotated[list[str] | None, typer.Option("--done")] = None,
    next_step: Annotated[list[str] | None, typer.Option("--next")] = None,
    file: Annotated[list[str] | None, typer.Option("--file")] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """Show the latest session handoff, or store a new one with --goal."""
    root = _resolve_root(path)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
        if goal is None:
            last = latest_session_summary(db, git_ctx.branch)
            if last is None:
                console.print(f"No session handoff for branch `{git_ctx.branch}`.")
            else:
                console.print(f"[bold]{last.title}[/bold] (v{last.version}, {last.created_at[:16]})")
                console.print(last.body)
            return
        try:
            mem_id = store_session_summary(
                db,
                branch=git_ctx.branch,
                goal=goal,
                discoveries=discovery,
                completed=done,
                next_steps=next_step,
                files=file,
                commit_sha=git_ctx.head_sha,
            )
        except SecretDetectedError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
    console.print(f"[green]Stored session handoff[/green] id={mem_id}")


@memory_app.command("usage")
def memory_usage(
    as_json: Annotated[bool, typer.Option("--json", help="Print machine-readable usage.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """How often each live memory reached the agent, plus explicit feedback (local data)."""
    root = _resolve_root(path)
    with CognoiaDB(root, enable_vec=False) as db:
        live = db.list_memories(statuses=["active", "stale", "needs_review"])
        usage = db.memory_usage()
    rows = []
    for m in live:
        u = usage.get(m.id, {"surfaced": 0, "last_surfaced": None, "feedback": {}})
        rows.append({"id": m.id, "kind": m.kind, "title": m.title, "topic_key": m.topic_key, **u})
    rows.sort(key=lambda r: (-r["surfaced"], r["title"]))
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    tbl = Table(title="Memory usage on this machine (since usage logging started)")
    for col in ("Memory", "Kind", "Surfaced", "Last surfaced", "Feedback"):
        tbl.add_column(col)
    for r in rows:
        fb = ", ".join(f"{k} {v}" for k, v in sorted(r["feedback"].items())) or "-"
        last = (r["last_surfaced"] or "never")[:16].replace("T", " ")
        tbl.add_row(r["title"][:60], r["kind"], str(r["surfaced"]), last, fb)
    console.print(tbl)
    never = sum(1 for r in rows if not r["surfaced"])
    if never:
        console.print(
            f"[dim]{never} memories never reached the agent yet. Usage data will guide a future "
            "importance/archiving step; nothing is archived automatically.[/dim]"
        )


@memory_app.command("review")
def memory_review(
    path: RepoPathOption = Path("."),
) -> None:
    """List memories not verified on this machine (imported, pulled, or edited elsewhere)."""
    root = _resolve_root(path)
    with CognoiaDB(root, enable_vec=False) as db:
        live = db.list_memories(statuses=["active", "stale", "needs_review"])
        _, unverified = split_by_trust(db, live)
    if not unverified:
        console.print("[green]All memories are verified on this machine.[/green]")
        return
    console.print(
        f"[yellow]{len(unverified)} unverified memories.[/yellow] They are not given to agents "
        "until you approve them. Read each one: approve only what you would accept as a note "
        "from a colleague, and never anything that tells the agent to run commands."
    )
    for m in unverified:
        secrets = find_secrets(m.title, m.body)
        by = f" · by {m.author}" if m.author else ""
        console.rule(f"[bold]{m.id}[/bold] · {m.kind} · {m.branch} · {m.created_at[:16]}{by}")
        console.print(f"[bold]{m.title}[/bold]")
        console.print(m.body, markup=False, highlight=False)
        if secrets:
            console.print(f"[red]Looks like it contains a secret: {', '.join(secrets)}[/red]")
    console.print("\nApprove with: [bold]cognoia memory verify <id> [<id> ...][/bold] (or --all)")


@memory_app.command("verify")
def memory_verify(
    ids: Annotated[list[str] | None, typer.Argument(help="Memory IDs to approve.")] = None,
    all_: Annotated[bool, typer.Option("--all", help="Approve every unverified memory.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Approve memories so agents may receive them. Only a person should run this."""
    root = _resolve_root(path)
    with CognoiaDB(root, enable_vec=False) as db:
        live = db.list_memories(statuses=["active", "stale", "needs_review"])
        _, unverified = split_by_trust(db, live)
        chosen = unverified if all_ else [m for m in unverified if m.id in set(ids or [])]
        missing = set(ids or []) - {m.id for m in unverified}
        blocked = [m for m in chosen if find_secrets(m.title, m.body)]
        chosen = [m for m in chosen if m not in blocked]
        store = load_trust(db)
        store.trust(chosen)
        store.save()
        db.record_memory_events([m.id for m in chosen], "verified", "cli")
    for m in blocked:
        console.print(f"[red]Not approved {m.id}: it looks like it contains a secret.[/red]")
    for mid in sorted(missing):
        console.print(f"[dim]{mid}: not found among unverified memories.[/dim]")
    console.print(f"[green]Verified {len(chosen)} memories.[/green]")
