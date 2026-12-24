"""Project lifecycle: `init`, `index`, `stats`, `doctor`, `hooks git ...` and `uninstall`."""

from __future__ import annotations

import contextlib
import json
import shutil
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from cognoia.agents.onboarding import (
    EMBED_INSTALL_HINT,
    checklist,
    configure_agents,
    configured_agents,
    ignore_local_agent_files,
    project_profile,
    remove_local_agent_ignores,
)
from cognoia.agents.setup import SUPPORTED_AGENTS, remove_agent_config
from cognoia.ast_engine.graph_ops import analyze_graph_diagnostics, god_nodes
from cognoia.ast_engine.indexer import index_repository
from cognoia.cli._common import RepoPathOption, SourceOption, app, console, resolve_root
from cognoia.config import (
    cognoia_dir,
    config_path,
    ensure_gitignore_entries,
    load_config,
    remove_gitignore_entries,
    save_config,
)
from cognoia.git_bridge.diff import get_git_context
from cognoia.git_bridge.hooks import (
    NOEXEC_HINT,
    install_git_hooks,
    not_executable,
    uninstall_git_hooks,
)
from cognoia.health import run_health_check
from cognoia.memory_engine.embeddings import resolve_backend
from cognoia.memory_engine.safety import (
    split_by_trust,
)
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import (
    export_memories,
)
from cognoia.upgrade import forget_project, register_project

hooks_app = typer.Typer(help="Manage Git or agent hooks.")
git_hooks_app = typer.Typer(help="Install or remove incremental Git hooks.")
hooks_app.add_typer(git_hooks_app, name="git")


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
    root = resolve_root(path)
    already = config_path(root).exists()
    cfg = load_config(root)  # defaults plus the user config's machine settings when new (ADR-087)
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
    if not already or changed:  # rewriting an unchanged file would only drop its comments
        save_config(root, cfg)
    with contextlib.suppress(OSError):
        register_project(root)  # for `cognoia upgrade` (ADR-085)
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
    configure_agents(root, wanted if not configured_agents(root) else None, also=cfg.setup_agents)
    ignore_local_agent_files(root, configured_agents(root))
    hooks_ok: bool | None = None
    hooks_problem: str | None = None
    if git_hooks:
        hooks = _install_git_hooks_quietly(root)
        if hooks and not_executable(hooks):
            hooks_problem = NOEXEC_HINT  # written, but Git would skip them (ADR-083)
        elif hooks is not None:
            hooks_ok = True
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
        git_hooks_problem=hooks_problem,
    ):
        mark = "[green]✓[/green]" if step.done else "[yellow]![/yellow]"
        console.print(f" {mark} {escape(step.text)}")


def _install_git_hooks_quietly(root: Path) -> list[Path] | None:
    """Install Git hooks and return their paths; None when this is not a Git repository."""
    try:
        return install_git_hooks(root)
    except Exception:  # noqa: BLE001 - not a git repo (or hooks dir not writable)
        return None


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
    root = resolve_root(path)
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
    if summary.memories_moved:
        console.print(f"[green]Anchors:[/green] {summary.memories_moved} memories followed code that moved.")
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


@app.command()
def stats(
    json_output: Annotated[
        bool, typer.Option("--json", help="Print graph and token telemetry stats as JSON.")
    ] = False,
    path: RepoPathOption = Path("."),
    source: SourceOption = None,
) -> None:
    """Show graph size, hub nodes, memory counts, and estimated token savings."""
    root = resolve_root(path, source)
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
    root = resolve_root(path)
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


@git_hooks_app.command("install")
def git_hooks_install(
    path: RepoPathOption = Path("."),
) -> None:
    """Install incremental `post-commit`, `post-checkout`, and `post-merge` git hooks.

    They go to `core.hooksPath` when set. Exits with 1 if Git could not run them (ADR-083).
    """
    root = resolve_root(path)
    installed = install_git_hooks(root)
    where = installed[0].parent if installed else root
    skipped = not_executable(installed)
    if skipped:
        console.print(f"[yellow]Wrote {len(installed)} git hooks in {where}, but they are not executable.[/yellow]")
        console.print(escape(NOEXEC_HINT))
        raise typer.Exit(1)
    console.print(f"[green]Installed {len(installed)} git hooks[/green] in {where}.")


@git_hooks_app.command("uninstall")
def git_hooks_uninstall(
    path: RepoPathOption = Path("."),
) -> None:
    """Remove Cognoia blocks from git hooks."""
    root = resolve_root(path)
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
    root = resolve_root(path)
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
    removed_agent_ignores = remove_local_agent_ignores(root)
    if remove_gitignore_entries(root) or removed_agent_ignores:
        done.append("removed Cognoia lines from .gitignore")
    if remove_data:
        shutil.rmtree(data_dir)
        with contextlib.suppress(OSError):
            forget_project(root)
        done.append(f"removed {data_dir.name}/")

    for item in done:
        console.print(f"  [yellow]✓[/yellow] {item}")
    if not done:
        console.print("[dim]Nothing to remove.[/dim]")
    console.print(
        "Open a new agent session to unload Cognoia. "
        "To remove the command from this machine: [bold]uv tool uninstall cognoia[/bold]"
    )
