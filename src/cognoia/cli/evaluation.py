"""Retrieval quality: `eval run|add|generate` over questions with known answers (ADR-021)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from cognoia.cli._common import RepoPathOption, console, resolve_root
from cognoia.config import (
    load_config,
)
from cognoia.git_bridge.diff import get_git_context
from cognoia.memory_engine.embeddings import get_embedder
from cognoia.memory_engine.evaluation import (
    MODES,
    EvalCase,
    add_case,
    eval_path,
    load_cases,
    run_eval,
)
from cognoia.storage.db import CognoiaDB

eval_app = typer.Typer(help="Measure retrieval quality on a set of questions with known answers.")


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
    root = resolve_root(path)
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
    root = resolve_root(path)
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

    root = resolve_root(path)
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
