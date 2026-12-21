"""What every command module shares: the root `app`, the console, the common options and
`resolve_root`. Nothing here imports a command module, so the modules can import it freely."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from cognoia.sources import SourceError, open_source

app = typer.Typer(
    name="cognoia",
    help="Structural code graph + versioned episodic memory for coding agents.",
    no_args_is_help=True,
)

console = Console()
RepoPathOption = Annotated[Path, typer.Option("--path", "-p", help="Repository root path.")]
SourceOption = Annotated[
    str | None, typer.Option("--source", "-s", help="Use an ingested external source (cognoia ingest) instead.")
]


def resolve_root(path: Path, source: str | None = None) -> Path:
    """The project at `path`, or the tree of an ingested source (its data lives elsewhere)."""
    if source:
        try:
            return open_source(source).root_path.resolve()
        except SourceError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None
    return path.resolve()
