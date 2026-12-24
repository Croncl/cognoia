"""Reading the graph: `query`, `digest`, `view`, `diagram`, `impact`, `check` and `tour`."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from cognoia.cli._common import RepoPathOption, SourceOption, app, console, resolve_root
from cognoia.config import (
    load_config,
)
from cognoia.git_bridge.diff import get_git_context
from cognoia.memory_engine.embeddings import get_embedder
from cognoia.memory_engine.retriever import HybridRetriever
from cognoia.storage.db import CognoiaDB
from cognoia.viewer.server import export_graph_file, serve_viewer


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
    root = resolve_root(path, source)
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

    root = resolve_root(path)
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
    root = resolve_root(path, source)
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
    mermaid: Annotated[bool, typer.Option("--mermaid", help="Print a Mermaid flowchart: one described box per folder.")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the full architecture as JSON.")] = False,
    files: Annotated[
        bool, typer.Option("--files", help="Mermaid: every file and every link instead of the overview by folder.")
    ] = False,
    tests: Annotated[bool, typer.Option("--tests", help="Include test files.")] = False,
    data: Annotated[
        bool,
        typer.Option("--data", help="Data and AI instead: tables, text/vector indexes, AI models and their paths."),
    ] = False,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write to a file; .md adds how to read it and a table of the folders.")
    ] = None,
    path: RepoPathOption = Path("."),
    source: SourceOption = None,
) -> None:
    """Architecture without tokens: folders in layers, their links, cycles and layer violations (ADR-046).

    With --data: tables, text and vector indexes, AI models and libraries, and which code
    reads or writes them (ADR-050)."""
    from cognoia.ast_engine.architecture import architecture_summary, build_architecture
    from cognoia.ast_engine.diagram import github_base, overview, overview_document, per_file

    root = resolve_root(path, source)
    git_ctx = get_git_context(root)
    if data:
        _diagram_data(root, git_ctx.branch, mermaid=mermaid, json_output=json_output, tests=tests, output=output)
        return
    with CognoiaDB(root, enable_vec=False) as db:
        arch = build_architecture(db, git_ctx.branch, root, include_tests=tests)
    if json_output:
        text = json.dumps(arch, indent=2, ensure_ascii=False) + "\n"
    elif mermaid or (output is not None and output.suffix.lower() in (".md", ".mmd")):
        as_page = output is not None and output.suffix.lower() == ".md"
        base = github_base(root, git_ctx.branch)
        if files:
            text = per_file(arch)
            if as_page:
                text = f"# Architecture ({git_ctx.branch})\n\n```mermaid\n{text}```\n"
        else:
            text = overview_document(arch, link_base=base) if as_page else overview(arch, link_base=base)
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

    root = resolve_root(path)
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
    if result["no_test"]:
        console.print(f"[yellow]No test reaches these changed symbols through the graph ({c['no_test']}):[/yellow]")
        for r in result["no_test"][:20]:
            console.print(f"  {r['name']} ({r['file_path']}:{r['start_line']})", markup=False)
    for u in result["unlinked_calls"][:10]:
        console.print(
            f"Could not see: {u['calls']} function(s) call .{u['name']}() on an object of unknown type "
            f"({', '.join(u['files'])}): maybe callers too", markup=False,
        )


@app.command()
def check(
    base: Annotated[str, typer.Option("--base", "-b", help="Compare the working tree with this git ref.")] = "HEAD",
    strict: Annotated[bool, typer.Option("--strict", help="Exit with 1 when something got worse (for CI).")] = False,
    json_output: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """What your changes made worse: new cycles between files and new layer violations (ADR-092).

    Problems the project already had in --base are not listed; `cognoia diagram` shows them all."""
    from cognoia.ast_engine.refresh import refresh_working_tree
    from cognoia.ast_engine.regressions import check_working_tree

    root = resolve_root(path)
    git_ctx = get_git_context(root)
    cfg = load_config(root)
    with CognoiaDB(root, config=cfg, enable_vec=False) as db:
        stale = refresh_working_tree(root, db, git_ctx.branch, cfg).stale
        findings = check_working_tree(db, git_ctx.branch, root, base)
    if findings is None:
        console.print(f"[red]Not checked:[/red] no git repository, or unknown ref {base!r}")
        raise typer.Exit(2)
    layers = f"{len(cfg.layers)} declared layers" if cfg.layers else "no layers declared, so only cycles"
    if json_output:
        typer.echo(json.dumps({
            "base": base, "layers": len(cfg.layers), "stale_files": sorted(stale),
            "findings": [{**asdict(f), "text": str(f)} for f in findings],
        }, indent=2, ensure_ascii=False))
    else:
        if stale:
            console.print(f"[yellow]Not up to date in the graph (run cognoia index):[/yellow] {', '.join(sorted(stale)[:10])}")
        for f in findings:
            console.print(f"- {f}", markup=False)
        verdict = f"{len(findings)} new problem(s)" if findings else "nothing got worse"
        console.print(f"Against {base}: {verdict} (checked: cycles between files; {layers}).", markup=False)
    if findings and strict:
        raise typer.Exit(1)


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

    root = resolve_root(path, source)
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
