"""`cognoia quest ...`: the questboard from the terminal (ADR-073).

A person acts as `human`; an agent driving the CLI from its shell passes `--as <name>` or sets
`COGNOIA_AGENT`. Same rules as the MCP tool: they live in `cognoia.quests.board`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from cognoia.quests.board import LIVE, STATUSES, Quest, QuestBoard, QuestError, resolve_actor

quest_app = typer.Typer(
    help="Questboard: missions posted by a lead agent or a person and taken by the others.",
    no_args_is_help=True,
)
console = Console()
PathOpt = Annotated[Path, typer.Option("--path", "-p", help="Repository root path.")]
AsOpt = Annotated[str | None, typer.Option("--as", help="Act as this agent (default: $COGNOIA_AGENT or human).")]
_STATUS_STYLE = {"open": "green", "claimed": "cyan", "review": "yellow", "blocked": "red", "done": "dim", "cancelled": "dim"}


def _board(path: Path) -> QuestBoard:
    from cognoia.cli._common import resolve_root

    return QuestBoard(resolve_root(path))


def _run(path: Path, fn: Callable[[QuestBoard], Quest]) -> Quest:
    with _board(path) as board:
        try:
            return fn(board)
        except (QuestError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc


def _done(q: Quest, verb: str) -> None:
    holder = f" ({q.holder})" if q.holder else ""
    console.print(f"{q.id} {verb}: [{_STATUS_STYLE.get(q.status, '')}]{q.status}[/]{holder}  {q.title}")


@quest_app.command("post")
def post(
    title: Annotated[str, typer.Argument(help="What has to be done, in one line.")],
    body: Annotated[str, typer.Option("--body", "-b", help="Details, context, constraints.")] = "",
    accept: Annotated[str, typer.Option("--accept", "-a", help="Acceptance criteria: how to tell it is done.")] = "",
    to: Annotated[str, typer.Option("--to", help="Agent, role (executor, verificador...) or 'local', or several separated by commas (local-27b,local-9b: any of them); empty = anyone.")] = "",
    priority: Annotated[int, typer.Option("--priority", "-P", help="0 (highest) to 4.")] = 2,
    parent: Annotated[str | None, typer.Option("--parent", help="Parent quest id (sub-mission).")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "-t", help="Graph node id or file (repeatable).")] = None,
    type_: Annotated[str, typer.Option("--type", help="Mission type of [quest_types]; says who does it (--to wins).")] = "",
    complex_: Annotated[bool, typer.Option("--complex", help="Leave the review to the lead (quest_lead, default claude-code).")] = False,
    reviewer: Annotated[str, typer.Option("--reviewer", help="Who reviews it (default: the reviewed_by of whoever does it).")] = "",
    as_: AsOpt = None,
    path: PathOpt = Path("."),
) -> None:
    """Post a new quest on the board."""
    actor = as_ or resolve_actor()
    if complex_ and reviewer:
        console.print("[red]use --complex or --reviewer, not both[/red]")
        raise typer.Exit(1)
    def create(b: QuestBoard) -> Quest:
        if type_ and type_ not in b.types:
            raise QuestError(f"no mission type {type_!r}: [quest_types] has {', '.join(b.types) or 'none'}")
        return b.post(title, actor=actor, body=body, accept=accept, to=to or b.types.get(type_, ""),
                      priority=priority, parent=parent, targets=target,
                      reviewer=b.lead if complex_ else reviewer)

    q = _run(path, create)
    _done(q, "posted")
    from cognoia.cli._common import resolve_root
    from cognoia.quests.checks import uncommitted_warning

    if warning := uncommitted_warning(resolve_root(path)):
        console.print(f"warning: {warning}", style="yellow", markup=False)


@quest_app.command("board")
def board(
    all_: Annotated[bool, typer.Option("--all", help="Include done and cancelled quests.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
    path: PathOpt = Path("."),
) -> None:
    """Show the board."""
    from cognoia.quests.checks import unmerged

    with _board(path) as b:
        quests = b.list(STATUSES if all_ else LIVE)
        reviewers = {q.seq: ", ".join(b.reviewers(q)) for q in quests}
        to_merge = unmerged(b)
    if as_json:
        typer.echo(json.dumps([q.full() for q in quests], ensure_ascii=False, indent=1))
        return
    if to_merge:
        console.print("Approved, not merged: " + ", ".join(f"{q.id} ({q.branch})" for q in to_merge)
                      + ". Merged another way (squash)? `quest clean <id> --delete-branch`")
    if not quests:
        console.print("The board is empty. Post one with `cognoia quest post \"...\" --accept \"...\"`.")
        return
    tbl = Table(title="Questboard")
    for col in ("id", "P", "status", "to", "holder", "reviewer", "title"):
        tbl.add_column(col)
    for q in quests:
        status = q.status + (" (lease expired)" if q.lease_expired else "")
        tbl.add_row(q.id, str(q.priority), f"[{_STATUS_STYLE.get(q.status, '')}]{status}[/]",
                    q.to or "-", q.holder or "-", reviewers[q.seq] or "-", q.title)
    console.print(tbl)


@quest_app.command("show")
def show(qid: Annotated[str, typer.Argument(help="Quest id (Q-007 or 7).")], path: PathOpt = Path(".")) -> None:
    """Show a quest and its history."""
    with _board(path) as b:
        try:
            q, events = b.get(qid), b.events(qid)
            reviewers = ", ".join(b.reviewers(q))
        except QuestError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
    console.print(f"[bold]{q.id}[/bold] [{_STATUS_STYLE.get(q.status, '')}]{q.status}[/]  P{q.priority}  {q.title}")
    for label, value in (("to", q.to), ("holder", q.holder), ("reviewer", reviewers), ("lease until", q.lease_until), ("parent", q.parent),
                         ("branch", q.branch), ("targets", ", ".join(q.targets)), ("posted by", q.created_by)):
        if value:
            console.print(f"  {label}: {value}")
    for label, value in (("Details", q.body), ("Acceptance", q.accept), ("Result", q.result)):
        if value:
            console.print(f"\n[bold]{label}[/bold]\n{value}")
    if events:
        console.print("\n[bold]History[/bold]")
        for e in events:
            note = f"  {e['note']}" if e["note"] else ""
            console.print(f"  {e['at']}  {e['actor']:<14} {e['event']}{note}")


@quest_app.command("claim")
def claim(
    qid: Annotated[str | None, typer.Argument(help="Quest id; omit to take the best ready one.")] = None,
    as_: AsOpt = None,
    path: PathOpt = Path("."),
) -> None:
    """Take a quest."""
    actor = as_ or resolve_actor()
    _done(_run(path, lambda b: b.claim(qid, actor=actor)), "claimed")


@quest_app.command("submit")
def submit(
    qid: Annotated[str, typer.Argument(help="Quest id.")],
    result: Annotated[str, typer.Option("--result", "-r", help="What was done and how to check it.")],
    branch: Annotated[str | None, typer.Option("--branch", help="Branch with the work.")] = None,
    as_: AsOpt = None,
    path: PathOpt = Path("."),
) -> None:
    """Hand a claimed quest in for review (the branch must hold commits of its own, ADR-088)."""
    from cognoia.quests.checks import checked_submit

    actor = as_ or resolve_actor()
    warnings: list[str] = []

    def hand_in(b: QuestBoard) -> Quest:
        q, found = checked_submit(b, qid, actor=actor, result=result, branch=branch)
        warnings.extend(found)
        return q

    _done(_run(path, hand_in), "submitted")
    for w in warnings:
        console.print(f"[yellow]warning:[/yellow] {w}")


@quest_app.command("stats")
def stats(path: PathOpt = Path(".")) -> None:
    """How each agent did: quests finished, first-try rate, rejections, time to hand in."""
    from cognoia.quests.checks import agent_stats

    with _board(path) as b:
        rows = agent_stats(b)
        cancelled = len(b.list(("cancelled",)))
    if not rows:
        console.print("No quest has been taken yet.")
        console.print(f"cancelled: {cancelled}")
        return
    table = Table(title="Agents on the questboard")
    for col in ("agent", "done", "first try", "rejected", "now", "blocked", "median min"):
        table.add_column(col, justify="left" if col == "agent" else "right")
    for s in rows:
        rate = f"{s.first_try}/{s.done}" if s.done else "-"
        mid = f"{s.median_minutes:.0f}" if s.median_minutes is not None else "-"
        table.add_row(s.agent, str(s.done), rate, str(s.rejects), str(s.in_progress), str(s.blocked), mid)
    console.print(table)
    console.print(f"cancelled: {cancelled}")


def _simple(name: str, verb: str, method: str, note_required: bool = False) -> None:
    def command(
        qid: Annotated[str, typer.Argument(help="Quest id.")],
        note: Annotated[str, typer.Option("--note", "-n", help="Why / what is missing.")] = "",
        as_: AsOpt = None,
        path: PathOpt = Path("."),
    ) -> None:
        actor = as_ or resolve_actor()
        _done(_run(path, lambda b: getattr(b, method)(qid, actor=actor, note=note)), verb)

    command.__doc__ = {
        "approve": "Approve a quest in review (not your own).",
        "reject": "Send a quest in review back to its holder, with a note.",
        "release": "Give a claimed quest back to the board.",
        "block": "Mark a quest as waiting for something, with a note.",
        "reopen": "Put a blocked or cancelled quest back on the board.",
        "cancel": "Cancel a quest (whoever posted it, or a person).",
        "note": "Add a progress note (renews your lease).",
    }[name]
    quest_app.command(name)(command)


for _name, _verb, _method in (
    ("approve", "approved", "approve"),
    ("reject", "rejected", "reject"),
    ("release", "released", "release"),
    ("block", "blocked", "block"),
    ("reopen", "reopened", "reopen"),
    ("cancel", "cancelled", "cancel"),
    ("note", "noted", "note"),
):
    _simple(_name, _verb, _method)


@quest_app.command("reviewer")
def reviewer(
    qid: Annotated[str, typer.Argument(help="Quest id.")],
    who: Annotated[str, typer.Argument(help="Agent, or several separated by commas.")],
    note: Annotated[str, typer.Option("--note", "-n", help="Why.")] = "",
    as_: AsOpt = None,
    path: PathOpt = Path("."),
) -> None:
    """Change who reviews a quest."""
    actor = as_ or resolve_actor()
    _done(_run(path, lambda b: b.set_reviewer(qid, actor=actor, reviewer=who, note=note)), f"reviewer {who}")


@quest_app.command("run")
def run(
    qid: Annotated[str | None, typer.Argument(help="Quest id; omit to take the next one posted to --to.")] = None,
    to: Annotated[str, typer.Option("--to", help="Take quests posted to this name or role.")] = "local",
    agent: Annotated[str | None, typer.Option("--agent", help="Agent command (default: [quest_agents.<--as>] or [quest_agents.<--to>] cmd, else quest_agent_cmd); {prompt} / {prompt_file} placeholders.")] = None,
    test: Annotated[str | None, typer.Option("--test", help="Test command run in the worktree (default: quest_test_cmd).")] = None,
    timeout: Annotated[float | None, typer.Option("--timeout", help="Minutes for the agent and for the tests (default: quest_timeout_min).")] = None,
    context: Annotated[int | None, typer.Option("--context", help="Model context window in tokens (default: the agent's context_tokens or quest_context_tokens; 0 = not set).")] = None,
    once: Annotated[bool, typer.Option("--once", help="Do at most one quest.")] = False,
    watch: Annotated[bool, typer.Option("--watch", help="Keep waiting for new quests.")] = False,
    model: Annotated[str, typer.Option("--model", help="Model for {model} in the agent command (default: the entry's model).")] = "",
    review: Annotated[bool, typer.Option("--review", help="Also review what others did, before taking quests of its own (never merges).")] = False,
    interval: Annotated[int, typer.Option("--interval", help="Seconds between checks with --watch.")] = 60,
    as_: AsOpt = None,
    path: PathOpt = Path("."),
) -> None:
    """Headless runner: an agent CLI does the quests posted to --to (`local`, `codex`...), each in its own worktree."""
    import time

    from cognoia.cli._common import resolve_root
    from cognoia.quests.review import run_review
    from cognoia.quests.runner import RunnerConfigError, RunnerError, run_quest

    root = resolve_root(path)
    actor = as_ or (resolve_actor() if resolve_actor() != "human" else to)
    if review and (agent is not None or context is not None):
        console.print("--review uses the runner entry of the config: not with --agent or --context", style="red")
        raise typer.Exit(1)
    done = 0
    while True:
        outcome = None
        try:
            if review:
                outcome = run_review(root, actor=actor, target=to, test_cmd=test, timeout_min=timeout,
                                     qid=qid, model=model, echo=console.print)
            if outcome is None and not (review and qid):
                outcome = run_quest(root, actor=actor, target=to, agent_cmd=agent, test_cmd=test,
                                    timeout_min=timeout, context_tokens=context, qid=qid, model=model,
                                    echo=console.print)
        except (RunnerError, QuestError, ValueError) as exc:
            console.print(str(exc), style="red", markup=False)
            if not watch or qid or once or isinstance(exc, RunnerConfigError):
                raise typer.Exit(1) from exc
        if outcome is not None:
            done += 1
            style = {"review": "yellow", "done": "green", "open": "cyan"}.get(outcome.status, "red")
            console.print(f"[{style}]{outcome.quest} -> {outcome.status}[/] ({outcome.branch})")
        if qid or once:
            break
        if outcome is None:
            if not watch:
                break
            time.sleep(interval)
    if not done:
        console.print(f"No quest waiting for {actor} (posted --to {to}).")


@quest_app.command("setup")
def setup(
    type_: Annotated[list[str] | None, typer.Option("--type", help="name=agent: who does a mission type (repeatable).")] = None,
    path: PathOpt = Path("."),
) -> None:
    """Set up orchestration here: mission types, rules for Claude Code, and this machine's runners if missing."""
    from cognoia.cli._common import resolve_root
    from cognoia.quests.scaffold import scaffold

    try:
        done = scaffold(resolve_root(path), type_ or [])
    except ValueError as exc:
        console.print(str(exc), style="red", markup=False)
        raise typer.Exit(1) from exc
    for line in done:
        console.print(line, markup=False, soft_wrap=True)


@quest_app.command("clean")
def clean(
    qid: Annotated[str, typer.Argument(help="Quest id.")],
    delete_branch: Annotated[bool, typer.Option("--delete-branch", help="Also delete the quest/Q-... branch.")] = False,
    path: PathOpt = Path("."),
) -> None:
    """Remove the runner's worktree of a quest (after merging, or to discard the attempt)."""
    from cognoia.cli._common import resolve_root
    from cognoia.quests.runner import RunnerError, remove_worktree

    try:
        remove_worktree(resolve_root(path), qid, delete_branch=delete_branch)
    except (RunnerError, QuestError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"{qid} worktree removed" + (" with its branch" if delete_branch else ""))
