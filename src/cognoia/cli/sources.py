"""External sources: `ingest` and `sources list|update|vec|remove` (graphs kept apart from the project)."""

from __future__ import annotations

from typing import Annotated

import typer
from rich.table import Table

from cognoia.ast_engine.indexer import IndexSummary
from cognoia.cli._common import app, console
from cognoia.config import (
    load_config,
)
from cognoia.git_bridge.diff import get_git_context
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

sources_app = typer.Typer(help="List, update, add vectors to or remove ingested external sources.")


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
