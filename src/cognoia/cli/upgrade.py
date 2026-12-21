"""`cognoia upgrade`: update the command and every Cognoia project on this machine (ADR-085)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape

from cognoia.cli._common import app, console
from cognoia.upgrade import (
    REPO_URL,
    cognoia_command,
    installed_tool,
    known_projects,
    project_step,
    register_project,
    scan_projects,
    tool_steps,
)


def _show(argv: list[str]) -> str:
    return " ".join(f'"{a}"' if " " in a else a for a in argv)


def _run(argv: list[str]) -> bool:
    console.print(f"[dim]$ {escape(_show(argv))}[/dim]")
    try:
        return subprocess.run(argv, check=False).returncode == 0
    except OSError as exc:
        console.print(f"[red]{exc}[/red]")
        return False


@app.command()
def upgrade(
    source: Annotated[
        str, typer.Option("--source", help="auto (as installed) | local (git pull in the editable checkout) | github.")
    ] = "auto",
    url: Annotated[str, typer.Option("--url", help="Git URL used with --source github.")] = REPO_URL,
    tool: Annotated[bool, typer.Option("--tool/--no-tool", help="Update the cognoia command itself.")] = True,
    projects: Annotated[bool, typer.Option("--projects/--no-projects", help="Refresh the projects afterwards.")] = True,
    scan: Annotated[
        list[Path] | None, typer.Option("--scan", help="Also look for projects under this folder (repeatable).")
    ] = None,
    project: Annotated[
        list[Path] | None, typer.Option("--project", "-p", help="Refresh only these projects (repeatable).")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do every step without asking.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only show what would run.")] = False,
) -> None:
    """Update Cognoia to the current version, then refresh every project on this machine.

    Asks before each step unless --yes. Projects come from the list `cognoia init` keeps, plus
    --scan folders; each is refreshed with the new `cognoia init` (config, memories and agents
    kept; Git hooks only where installed). Reopen the agent sessions afterwards.
    """
    interactive = not yes and not dry_run
    if interactive and not sys.stdin.isatty():
        console.print("[red]No terminal to ask in: pass --yes (or --dry-run).[/red]")
        raise typer.Exit(2)

    def ask(question: str) -> bool:
        return True if not interactive else typer.confirm(question, default=True)

    failed: list[str] = []
    if tool:
        install = installed_tool()
        try:
            steps = tool_steps(install, source=source, url=url)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(2) from None
        where = install.location or ("PyPI" if install.kind == "package" else "?")
        console.print(f"[bold]Command[/bold]: installed as {install.kind} ({escape(where)}), "
                      "extras " + escape(f"[{','.join(install.extras) or '-'}]"))
        for argv in steps:
            console.print(f"  {escape(_show(argv))}")
        if install.kind == "unknown":
            console.print("[yellow]  not installed with `uv tool`: this reinstalls it as a uv tool from GitHub.[/yellow]")
        if not dry_run and ask("Update the cognoia command?"):
            for argv in steps:
                if not _run(argv):
                    console.print("[red]Command update failed; projects keep the current version.[/red]")
                    failed.append("command")
                    break

    if projects and "command" not in failed:
        roots = [p.resolve() for p in project] if project else sorted(
            {*known_projects(), *scan_projects(list(scan or []))}
        )
        if not roots:
            console.print("No Cognoia projects known yet. Find older ones with --scan <folder> "
                          "(e.g. --scan ~/Projetos); `cognoia init` registers new ones.")
        cmd = cognoia_command()
        if roots:
            console.print(f"[bold]Projects[/bold] ({len(roots)}), refreshed with `{escape(cmd)} init`:")
        for root in roots:
            argv = project_step(root, cmd)
            if dry_run:
                console.print(f"  {escape(_show(argv))}")
                continue
            if not ask(f"Refresh {root}?"):
                continue
            if _run(argv):
                register_project(root)
            else:
                failed.append(str(root))

    if dry_run:
        return
    if failed:
        console.print(f"[red]Failed: {escape(', '.join(failed))}[/red]")
        raise typer.Exit(1)
    console.print("[green]Up to date.[/green] Reopen the agent sessions (VSCodium: Developer: Reload Window) "
                  "so they load the new MCP server and hooks.")
