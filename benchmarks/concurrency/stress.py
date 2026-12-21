"""Concurrent-write stress test (plan item 10-C, ADR-076).

Several agents, each its own OS process like one MCP server per agent, work on the same
repository at once for a fixed time. Some run in the main checkout (shared structure.db),
others in linked git worktrees (own structure.db, the main checkout's memory.db, ADR-072).
Each agent loops over what agents really do:

- remember            write a memory (memory.db, FTS rows in structure.db, trust.json)
- edit+query          change its own file, then query_brain (refreshes the graph: writes)
- query               query_brain / inspect_context (reads)
- hooks               SessionStart and prompt recall (session_state.json, telemetry)
- quest               post / claim / submit / approve on the shared quests.db

Setup waits for the background index the Git hooks start (post-commit, post-checkout):
while one runs, the query refresh steps aside and lists edited files under `pending`
instead of indexing them. An edit answered that way counts as `deferred`, not a failure;
an edit missing from the answer *and* from `pending` is a failure.

Every exception is a failure, recorded with its type and message. Afterwards the run checks
that no memory was lost, that every memory is findable from every checkout, and that the
board is consistent (one holder per quest).

    uv run python benchmarks/concurrency/stress.py --agents 5 --worktrees 2 --seconds 30
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

OPS = ("remember", "edit_query", "query", "hooks", "quest")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def wait_for_indexers(root: Path, timeout: float = 300) -> None:
    """Wait until no Git-hook indexer holds a lock in the repo or any of its worktrees."""
    end = time.monotonic() + timeout
    time.sleep(1.0)  # the hook starts its detached indexer a moment after git returns
    while any((root / ".git").glob("**/cognoia-index.lock")):
        if time.monotonic() > end:
            raise TimeoutError("a Git-hook indexer is still running")
        time.sleep(0.5)


def make_project(base: Path, worktrees: int) -> tuple[Path, list[Path]]:
    """A small indexed repository, plus `worktrees` linked worktrees with their own graph."""
    from typer.testing import CliRunner

    from cognoia.cli import app

    root = base / "proj"
    (root / "pkg").mkdir(parents=True)
    for i in range(12):
        (root / "pkg" / f"mod{i}.py").write_text(
            f'"""Module {i}."""\n\n\ndef charge_{i}(amount):\n    return amount * {i + 1}\n\n\n'
            f"class Invoice{i}:\n    def total(self):\n        return charge_{i}(10)\n",
            encoding="utf-8",
        )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-qm", "init")
    runner = CliRunner()
    res = runner.invoke(app, ["init", "--no-vec", "--path", str(root)])
    assert res.exit_code == 0, res.output
    _git(root, "add", ".")
    _git(root, "-c", "user.name=s", "-c", "user.email=s@x", "commit", "-qm", "cognoia")
    trees = []
    for w in range(worktrees):
        path = base / f"wt{w}"
        _git(root, "worktree", "add", "-q", "-b", f"wt{w}", str(path))
        res = runner.invoke(app, ["index", "--path", str(path)])
        assert res.exit_code == 0, res.output
        trees.append(path)
    wait_for_indexers(root)
    return root, trees


def agent(name: str, root: str, seconds: float, seed: int, out: Any) -> None:
    """One agent process: random operations until the time is up."""
    os.environ["COGNOIA_AGENT"] = name
    rnd = random.Random(seed)
    root_p = Path(root)
    from cognoia.agents.claude_hooks import handle_prompt_submit, handle_session_start
    from cognoia.agents.tool_service import CognoiaToolService
    from cognoia.quests.board import QuestBoard, QuestError

    svc = CognoiaToolService(root_p)
    own = root_p / "pkg" / f"agent_{name}.py"
    times: dict[str, list[float]] = {op: [] for op in OPS}
    failures: list[dict[str, str]] = []
    saved: list[str] = []
    deferred = 0
    deadline = time.monotonic() + seconds
    n = 0
    while time.monotonic() < deadline:
        op = rnd.choice(OPS)
        n += 1
        t0 = time.perf_counter()
        try:
            if op == "remember":
                res = svc.remember(kind="gotcha", title=f"{name} note {n}", what=f"stress {name} {n}",
                                   why="concurrency", where="pkg/mod1.py", learned="none",
                                   targets=["charge_1"])
                if "error" in res:
                    raise RuntimeError(res["error"])
                saved.append(res["memory_id"])
            elif op == "edit_query":
                own.write_text(f"def helper_{name}_{n}():\n    return {n}\n", encoding="utf-8")
                hits = svc.query_brain(f"helper_{name}_{n}")
                if "error" in hits:
                    raise RuntimeError(hits["error"])
                if not any(f"helper_{name}_{n}" in json.dumps(h) for h in hits.get("hits", [])):
                    if own.relative_to(root_p).as_posix() not in hits.get("pending", []):
                        again = svc.query_brain(f"helper_{name}_{n}")
                        found = any(f"helper_{name}_{n}" in json.dumps(h) for h in again.get("hits", []))
                        raise LookupError(
                            "edited symbol neither in the answer nor listed as pending "
                            f"(confidence={hits.get('confidence')}, hits={len(hits.get('hits', []))}, "
                            f"found on retry={found})"
                        )
                    deferred += 1
            elif op == "query":
                svc.query_brain("charge invoice total")
                svc.inspect_context(f"charge_{rnd.randrange(12)}")
            elif op == "hooks":
                handle_session_start(root_p, source="startup", session_id=f"{name}-s")
                handle_prompt_submit(root_p, f"how does charge_{rnd.randrange(12)} compute the invoice total",
                                     session_id=f"{name}-s")
            elif op == "quest":
                with QuestBoard(root_p) as b:
                    kind = rnd.random()
                    if kind < 0.3:
                        b.post(f"{name} task {n}", actor=name)
                    else:
                        try:
                            q = b.claim(None, actor=name)
                            b.submit(q.id, actor=name, result="done")
                        except QuestError:
                            pass  # nothing ready, or another agent was faster: normal
                        review = [q for q in b.list(("review",)) if q.holder != name]
                        if review:
                            try:
                                b.approve(review[0].id, actor=name)
                            except QuestError:
                                pass
        except Exception as exc:  # noqa: BLE001 - every failure is the measurement
            failures.append({"op": op, "type": type(exc).__name__, "msg": str(exc)[:200],
                             "where": traceback.format_exc().strip().splitlines()[-3][:200]})
        times[op].append(time.perf_counter() - t0)
    out.put({"agent": name, "root": root, "times": times, "failures": failures, "saved": saved,
             "deferred": deferred})


def verify(root: Path, trees: list[Path], saved: list[str]) -> dict[str, Any]:
    """After the run: nothing lost, everything findable everywhere, board consistent."""
    from cognoia.quests.board import QuestBoard
    from cognoia.storage.db import CognoiaDB

    out: dict[str, Any] = {}
    with CognoiaDB(root, enable_vec=False) as db:
        ids = {m.id for m in db.list_memories()}
    out["memories_saved"] = len(saved)
    out["memories_missing"] = sorted(set(saved) - ids)
    for checkout in [root, *trees]:
        with CognoiaDB(checkout, enable_vec=False) as db:
            mapped = {r[0] for r in db.struct_conn.execute(
                "SELECT entity_id FROM search_fts_ids WHERE entity_type = 'memory'")}
        out[f"unsearchable_in_{checkout.name}"] = len(set(saved) - mapped)
    with QuestBoard(root) as b:
        quests = b.list(None)
        bad = [q.id for q in quests if q.status in ("claimed", "review", "done") and not q.holder]
        claims: dict[int, int] = {}
        for q in quests:
            evs = b.events(q.id)
            claims[q.seq] = sum(1 for e in evs if e["event"] == "claim")
        out["quests"] = len(quests)
        out["quests_done"] = sum(1 for q in quests if q.status == "done")
        out["quests_inconsistent"] = bad
        out["quests_claimed_twice"] = [s for s, c in claims.items() if c > 1]
    state = root / ".cognoia" / "session_state.json"
    try:
        json.loads(state.read_text(encoding="utf-8")) if state.exists() else None
        out["session_state_valid"] = True
    except json.JSONDecodeError:
        out["session_state_valid"] = False
    return out


def collect(q: Any, procs: list[Any], timeout: float) -> list[dict[str, Any]]:
    """One result per agent; stops early when every agent process has exited (a crash)."""
    import queue

    results: list[dict[str, Any]] = []
    end = time.monotonic() + timeout
    while len(results) < len(procs) and time.monotonic() < end:
        try:
            results.append(q.get(timeout=1))
        except queue.Empty:
            if not any(p.is_alive() for p in procs):
                break
    return results


def run(agents: int, worktrees: int, seconds: float, keep: bool = False) -> dict[str, Any]:
    base = Path(tempfile.mkdtemp(prefix="cognoia-stress-"))
    try:
        root, trees = make_project(base, worktrees)
        homes = [root] * (agents - len(trees)) + trees if agents > len(trees) else trees[:agents]
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        procs = [ctx.Process(target=agent, args=(f"a{i}", str(home), seconds, i, q)) for i, home in enumerate(homes)]
        t0 = time.monotonic()
        for p in procs:
            p.start()
        results = collect(q, procs, seconds + 300)
        for p in procs:
            p.join(timeout=60)
        wall = time.monotonic() - t0
        crashed = [p.name for p in procs if p.exitcode not in (0, None)]

        ops: dict[str, Any] = {}
        for op in OPS:
            ts = sorted(t for r in results for t in r["times"][op])
            if ts:
                ops[op] = {"n": len(ts), "p50_ms": round(1000 * statistics.median(ts), 1),
                           "p95_ms": round(1000 * ts[int(0.95 * (len(ts) - 1))], 1),
                           "max_ms": round(1000 * ts[-1], 1)}
        failures = [dict(f, agent=r["agent"]) for r in results for f in r["failures"]]
        summary = {
            "agents": agents, "worktrees": len(trees), "seconds": seconds, "wall_s": round(wall, 1),
            "ops": ops, "operations": sum(v["n"] for v in ops.values()), "failures": len(failures),
            "deferred_edits": sum(r["deferred"] for r in results),
            "failure_kinds": sorted({f"{f['op']}: {f['type']}: {f['msg'][:90]}" for f in failures}),
            "failure_samples": failures[:5], "crashed": crashed,
            **verify(root, trees, [m for r in results for m in r["saved"]]),
        }
        return summary
    finally:
        if keep:
            print(f"kept {base}", file=sys.stderr)
        else:
            shutil.rmtree(base, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agents", type=int, default=5)
    ap.add_argument("--worktrees", type=int, default=2)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--keep", action="store_true", help="Keep the temporary project.")
    args = ap.parse_args()
    print(json.dumps(run(args.agents, args.worktrees, args.seconds, args.keep), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
