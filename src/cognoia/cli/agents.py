"""Agent integration: `setup <agent>`, `mcp` (stdio server) and `hook <event>`."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from cognoia.agents.claude_hooks import dispatch_hook_stdin
from cognoia.agents.mcp_server import run_mcp_server
from cognoia.agents.setup import SUPPORTED_AGENTS, setup_agent
from cognoia.cli._common import RepoPathOption, app, console, resolve_root


@app.command()
def setup(
    agent: Annotated[
        str,
        typer.Argument(help=f"Agent to configure: {', '.join(SUPPORTED_AGENTS)}"),
    ],
    path: RepoPathOption = Path("."),
) -> None:
    """Install Skill, MCP config, and hooks/rules for an AI coding agent."""
    root = resolve_root(path)
    written = setup_agent(root, agent)
    console.print(f"[green]Configured {agent}[/green] ({len(written)} files):")
    for p in written:
        console.print(f"  - {p}")


@app.command()
def mcp(
    path: RepoPathOption = Path("."),
) -> None:
    """Start the FastMCP stdio server (used automatically by coding agents)."""
    run_mcp_server(resolve_root(path))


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
    out = dispatch_hook_stdin(resolve_root(path), event, raw)
    typer.echo(out)
