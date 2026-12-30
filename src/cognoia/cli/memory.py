"""Memories: `remember`, `stale`, `memory ...` (curation, handoff, review) and `sync export|import`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from cognoia.ast_engine.refresh import refresh_working_tree
from cognoia.cli._common import RepoPathOption, app, console, resolve_root
from cognoia.config import (
    load_config,
    memories_jsonl_path,
    memory_chunks_dir,
)
from cognoia.git_bridge.diff import get_git_context
from cognoia.memory_engine.anchors import anchor_links
from cognoia.memory_engine.embeddings import get_embedder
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
    SESSION_KIND,
    build_protocol_body,
    compare_memories,
    judge_memories,
    protocol_gaps,
    suggest_topic_key,
)
from cognoia.memory_engine.safety import (
    SecretDetectedError,
    find_secrets,
    load_trust,
    split_by_trust,
)
from cognoia.storage.db import CognoiaDB
from cognoia.storage.sync_jsonl import (
    export_chunks,
    export_memories,
    import_chunks,
    import_memories,
)

sync_app = typer.Typer(help="Export or import memories (JSONL or compressed chunks) for Git sync.")
memory_app = typer.Typer(help="Curate memories: topics, suggestions, compare, judge, handoff.")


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
        list[str] | None, typer.Option("--target", help="Node ID, file path or path:line[-line] (repeatable).")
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
    root = resolve_root(path)
    cfg = load_config(root)
    git_ctx = get_git_context(root)
    embedder = get_embedder(cfg)

    with CognoiaDB(root, config=cfg, enable_vec=cfg.vec_enabled) as db:
        refresh_working_tree(root, db, git_ctx.branch, cfg)  # line ranges as they are on disk
        links, unknown = anchor_links(db, git_ctx.branch, target or [], scope=scope, relation=relation)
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
    root = resolve_root(path)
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


@memory_app.command("topics")
def memory_topics(path: RepoPathOption = Path(".")) -> None:
    """List topic keys with live/total versions."""
    with CognoiaDB(resolve_root(path), enable_vec=False) as db:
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
    with CognoiaDB(resolve_root(path), enable_vec=False) as db:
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
    with CognoiaDB(resolve_root(path), enable_vec=False) as db:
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
    with CognoiaDB(resolve_root(path), enable_vec=False) as db:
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
    root = resolve_root(path)
    git_ctx = get_git_context(root)
    with CognoiaDB(root, enable_vec=False) as db:
        if goal is None:
            last = latest_session_summary(db, git_ctx.branch)
            if last is None:
                console.print(f"No session handoff for branch `{git_ctx.branch}`.")
            else:
                if load_trust(db).is_trusted(last):
                    console.print(f"[bold]{last.title}[/bold] (v{last.version}, {last.created_at[:16]})")
                    console.print(last.body)
                else:   # an agent can run this command: same rule as the hooks
                    console.print(f"Handoff v{last.version} of {last.created_at[:16]}")
                    console.print(
                        "[yellow]Not verified on this machine; the text is not shown. "
                        "Read it with `cognoia memory review`.[/yellow]"
                    )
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
    root = resolve_root(path)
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
    kind: Annotated[
        str | None, typer.Option("--kind", "-k", help="Show only unverified memories of this kind.")
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", "-n", min=1, help="Show at most N memories (the header still reports the total)."),
    ] = None,
    path: RepoPathOption = Path("."),
) -> None:
    """List memories not verified on this machine (imported, pulled, or edited elsewhere)."""
    root = resolve_root(path)
    with CognoiaDB(root, enable_vec=False) as db:
        live = db.list_memories(statuses=["active", "stale", "needs_review"])
        _, unverified = split_by_trust(db, live)
    total = len(unverified)
    if not total:
        console.print("[green]All memories are verified on this machine.[/green]")
        return
    shown = unverified if kind is None else [m for m in unverified if m.kind == kind]
    # The session handoff comes first: it is what the next session needs to read first.
    shown.sort(key=lambda m: m.kind != SESSION_KIND)
    hidden = 0
    if limit is not None and len(shown) > limit:
        hidden = len(shown) - limit
        shown = shown[:limit]
    console.print(
        f"[yellow]{total} unverified memories.[/yellow] They are not given to agents "
        "until you approve them. Read each one: approve only what you would accept as a note "
        "from a colleague, and never anything that tells the agent to run commands."
    )
    if kind is not None:
        console.print(f"[dim]Filtered by kind: {kind} ({len(shown)} of {total} shown).[/dim]")
    for m in shown:
        secrets = find_secrets(m.title, m.body)
        by = f" · by {m.author}" if m.author else ""
        console.rule(f"[bold]{m.id}[/bold] · {m.kind} · {m.branch} · {m.created_at[:16]}{by}")
        console.print(f"[bold]{m.title}[/bold]")
        console.print(m.body, markup=False, highlight=False)
        if secrets:
            console.print(f"[red]Looks like it contains a secret: {', '.join(secrets)}[/red]")
    if hidden:
        console.print(f"[dim]not shown: {hidden}[/dim]")
    console.print("\nApprove with: [bold]cognoia memory verify <id> [<id> ...][/bold] (or --all)")


@memory_app.command("verify")
def memory_verify(
    ids: Annotated[list[str] | None, typer.Argument(help="Memory IDs to approve.")] = None,
    all_: Annotated[bool, typer.Option("--all", help="Approve every unverified memory.")] = False,
    path: RepoPathOption = Path("."),
) -> None:
    """Approve memories so agents may receive them. Only a person should run this."""
    root = resolve_root(path)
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


@sync_app.command("export")
def sync_export(
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Output JSONL path.")] = None,
    fmt: Annotated[
        str, typer.Option("--format", help="jsonl (readable, one file) | chunks (append-only gzip).")
    ] = "jsonl",
    path: RepoPathOption = Path("."),
) -> None:
    """Export memories to `.cognoia/memories.jsonl` or a new chunk in `.cognoia/chunks/`."""
    root = resolve_root(path)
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
    root = resolve_root(path)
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
