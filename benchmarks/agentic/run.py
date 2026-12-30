"""Agentic benchmark: real Claude Code sessions, with and without Cognoia.

Main metric: tokens per correct answer. Also cost, turns, tool calls, time.

    python benchmarks/agentic/run.py validate tasks.toml        # offline, no API
    python benchmarks/agentic/run.py run tasks.toml \\
        --arm baseline --arm cognoia --reps 5 --model sonnet --max-usd 1
    python benchmarks/agentic/run.py run tasks.toml --resume runs/<stamp> [--only rumen-] [--max-sessions 4]
    python benchmarks/agentic/run.py summary runs/<stamp> [runs/<stamp> ...]   # one dir as before; several summed, no summary.md
    python benchmarks/agentic/run.py regrade tasks.toml runs/<stamp>   # after fixing expect/reject
    # /cg with and without `effort: low`: two arms, the old command from a venv of an older commit
    python benchmarks/agentic/run.py run tasks.toml --cg --arm cg-low --arm cg-default=/path/venv/bin \\
        --only rumen-locate-repair --reps 3 --model sonnet

Work in parts: each finished session is saved at once; --resume skips what is done and
can add tasks (--only) or reps. If a session does not really run (usage limit of the
Pro plan, auth, network), the run stops, records nothing for it, and tells how to resume.
Sessions use the Claude Code login (Pro plan usage); only --bare needs a paid API key.

Arms: `baseline` (no Cognoia), `notes` (no Cognoia, keeps a NOTAS.md), or `NAME` / `NAME=BIN_DIR`, where BIN_DIR holds the
`cognoia` executable to test (e.g. a venv's bin of a candidate commit); it is put
first on PATH so the MCP server and the hooks of that arm use that version.

Isolation (an unfair baseline makes every number meaningless):
- each run works on a fresh copy of the repo with a new one-commit Git history;
- only project settings load (`--setting-sources project`): no user settings, hooks
  or plugins; MCP servers only from the arm (`--strict-mcp-config`);
- auto-memory is turned off; the session is not persisted.
Limit: the user-level ~/.claude/CLAUDE.md may still be read by Claude Code. Use
`--bare` (needs ANTHROPIC_API_KEY) for full isolation; under --bare hooks do not
run, so the Cognoia arm gets only MCP + its CLAUDE.md rules.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAIN_ARMS = ("baseline", "notes")   # arms that run without Cognoia
# Agent config, caches and the benchmark's own scratch never enter a workspace.
IGNORE = shutil.ignore_patterns(".git", ".cognoia", ".claude", ".mcp.json", "CLAUDE.md", "AGENTS.md",
                                ".agent", ".agents", ".gemini", ".cursor", ".work", "runs",
                                "graphify-out",  # another tool's precomputed graph would help the baseline
                                "node_modules", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache",
                                ".mypy_cache")


# ---------- tasks ----------

def load_tasks(path: Path) -> list[dict]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tasks = data.get("task", [])
    for t in tasks:
        repo = Path(t["repo"]).expanduser()
        t["repo"] = str(repo if repo.is_absolute() else (path.parent / repo).resolve())
    return tasks


def _inherited_instructions(path: Path) -> Path | None:
    """First instruction file Claude Code would pick up from a parent of `path`."""
    for parent in path.resolve().parents:
        for name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", ".claude"):
            if (parent / name).exists() and not (name == ".claude" and parent == Path.home()):
                return parent / name
    return None


def _cmd_env() -> dict[str, str]:
    """check_cmd / solution_cmd can reach helper files outside the agent's workspace via $BENCH_DIR."""
    return {**os.environ, "BENCH_DIR": str(HERE)}


def is_correct(task: dict, answer: str, workdir: Path | None = None) -> bool:
    if "check_cmd" in task:
        if workdir is None:
            return False
        return subprocess.run(task["check_cmd"], shell=True, cwd=workdir, env=_cmd_env(),
                              capture_output=True, timeout=600, check=False).returncode == 0
    if not all(re.search(p, answer, re.IGNORECASE | re.DOTALL) for p in task.get("expect", [])):
        return False
    return not any(re.search(p, answer, re.IGNORECASE | re.DOTALL) for p in task.get("reject", []))


def _check_cmd_problems(t: dict) -> list[str]:
    """check_cmd must fail on the untouched repo and pass once `solution_cmd` is applied."""
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp) / "repo"
        shutil.copytree(t["repo"], wd, ignore=IGNORE)
        if is_correct(t, "", wd):
            problems.append("check_cmd already passes on the untouched repo")
        if "solution_cmd" not in t:
            problems.append("needs `solution_cmd` (reference fix) to prove check_cmd can pass")
        else:
            subprocess.run(t["solution_cmd"], shell=True, cwd=wd, env=_cmd_env(), capture_output=True, check=False)
            if not is_correct(t, "", wd):
                problems.append("check_cmd fails even after solution_cmd")
    return problems


def validate(tasks: list[dict]) -> int:
    """Each task must tell a right answer from a plausible wrong one, before any API spend."""
    bad = 0
    ids = set()
    for t in tasks:
        problems = []
        if t["id"] in ids:
            problems.append("duplicate id")
        ids.add(t["id"])
        if not Path(t["repo"]).is_dir():
            problems.append(f"repo not found: {t['repo']}")
        if "check_cmd" in t and Path(t["repo"]).is_dir():
            problems += _check_cmd_problems(t)
        if "check_cmd" not in t:
            if not t.get("expect"):
                problems.append("needs `expect` patterns or `check_cmd`")
            if "right" not in t or "wrong" not in t:
                problems.append("needs sample `right` and plausible `wrong` answers")
            else:
                if not is_correct(t, t["right"]):
                    problems.append("sample `right` answer is judged wrong")
                if is_correct(t, t["wrong"]):
                    problems.append("plausible `wrong` answer is judged right: check cannot tell them apart")
        print(f"{'FAIL' if problems else 'ok  '} {t['id']}" + "".join(f"\n     - {p}" for p in problems))
        bad += bool(problems)
    print(f"\n{len(tasks) - bad}/{len(tasks)} tasks valid")
    return 1 if bad else 0


# ---------- workspaces ----------

def sh(cmd: list[str], cwd: Path, env: dict | None = None) -> None:
    subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True, text=True)


def arm_env(bin_dir: str | None, arm: str = "") -> dict:
    env = dict(os.environ)
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    # The arms must not see this machine's user config (ADR-087): it would add the questboard tool
    # and other agents to the measured sessions. Nor register the copies for `cognoia upgrade`.
    env["COGNOIA_USER_CONFIG"] = os.devnull
    env["COGNOIA_PROJECTS_FILE"] = str(Path(tempfile.gettempdir()) / "cognoia-bench-projects.json")
    if bin_dir:
        env["PATH"] = str(Path(bin_dir).expanduser().resolve()) + os.pathsep + env["PATH"]
    if arm in PLAIN_ARMS:
        # The user's CLAUDE.md is still loaded and may say to use Cognoia: the control arms
        # must not find it, or they save and recall through it (seen on 2026-12-29).
        shim = Path(tempfile.gettempdir()) / "cognoia-bench-shim"
        shim.mkdir(exist_ok=True)
        (shim / "cognoia").write_text("#!/bin/sh\necho 'cognoia: command not found' >&2\nexit 127\n")
        (shim / "cognoia").chmod(0o755)
        env["PATH"] = str(shim) + os.pathsep + env["PATH"]
        env.pop("PYTHONPATH", None)
    return env


# The control arm for resuming work: no Cognoia, just the habit of keeping a notes file.
NOTES_RULE = ("# Notas do projeto\n\nAntes de começar, leia NOTAS.md, se existir. Antes de encerrar, registre nele "
              "o que foi feito, o que falta, as decisões tomadas e seus motivos.\n")


def template(cache: Path, repo: str, arm: str, bin_dir: str | None, init_args: list[str] = (),
             seed: str = "") -> Path:
    """Repo copy prepared once per (repo, arm): indexing is not part of the measurement."""
    dst = cache / "-".join(filter(None, (Path(repo).name, arm, seed)))
    if dst.exists():
        return dst
    shutil.copytree(repo, dst, ignore=IGNORE)
    if arm == "notes":
        (dst / "CLAUDE.md").write_text(NOTES_RULE, encoding="utf-8")
    sh(["git", "init", "-q"], dst)
    sh(["git", "add", "-A"], dst)
    sh(["git", "-c", "user.name=bench", "-c", "user.email=bench@localhost",
        "commit", "-qm", "snapshot"], dst)
    if arm not in PLAIN_ARMS:
        sh(["cognoia", "init", "--path", str(dst), "--agent", "claudecode", "--no-git-hooks",
            *init_args],
           dst, arm_env(bin_dir))
    if seed and arm != "baseline":   # after the snapshot: notes are not part of the diff
        python = sys.executable if arm in PLAIN_ARMS else str(HERE.parents[1] / ".venv" / "bin" / "python")
        sh([python, str(HERE / "seed.py"), seed, "notes" if arm in PLAIN_ARMS else "cognoia"], dst, arm_env(bin_dir))
    return dst


def workspace(tpl: Path, dst: Path, arm: str, bin_dir: str | None) -> None:
    shutil.copytree(tpl, dst, symlinks=True)
    if arm not in PLAIN_ARMS:  # absolute paths in .mcp.json/settings must point at the copy
        sh(["cognoia", "setup", "claudecode", "--path", str(dst)], dst, arm_env(bin_dir))


# ---------- one session ----------

def sandbox(wd: Path, arm: str, home: Path | None = None) -> list[str]:
    """bwrap prefix: the session sees neither the user's notes nor other projects.

    Without it the control arm read the user's CLAUDE.md, ran `cognoia` and found a note an
    earlier run had left in a real project's memory (2026-12-29). Each workspace gets its own
    Claude memory folder; the hidden checks in this repository are out of reach too.
    """
    home = home or Path.home()
    repo = HERE.parents[1]
    projects = repo.parent
    own = wd.with_name(wd.name + "-claude-projects")
    own.mkdir(parents=True, exist_ok=True)
    cmd = ["bwrap", "--dev-bind", "/", "/", "--tmpfs", str(projects)]
    # Every arm gets the same Python tools (pytest): without them the control arm spends turns
    # looking for a way to run tests. Only the Cognoia arm also gets the source `cognoia` runs from.
    parts = (repo / ".venv",) if arm in PLAIN_ARMS else (repo / ".venv", repo / "src")
    for part in parts:  # benchmarks/, with the hidden checks, stays out of sight
        if part.is_dir():
            cmd += ["--ro-bind", str(part), str(part)]
    for hidden in (home / "Projetos", home / ".cognoia", Path(f"/tmp/claude-{os.getuid()}")):
        if hidden.is_dir():
            cmd += ["--tmpfs", str(hidden)]
    (home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
    cmd += ["--bind", str(own), str(home / ".claude" / "projects")]
    for hidden in (home / ".claude" / "CLAUDE.md", home / ".claude" / "history.jsonl"):
        if hidden.is_file():
            cmd += ["--ro-bind", os.devnull, str(hidden)]
    return [*cmd, "--chdir", str(wd), "--"]

def claude_session(prompt: str, wd: Path, arm: str, bin_dir: str | None, a: argparse.Namespace) -> dict:
    mcp = wd / ".mcp.json"
    cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--no-session-persistence", "--strict-mcp-config",
           "--mcp-config", str(mcp) if mcp.exists() else '{"mcpServers": {}}',
           "--permission-mode", "bypassPermissions"]
    if a.bare:
        cmd.append("--bare")
        if (wd / "CLAUDE.md").exists():
            cmd += ["--append-system-prompt-file", str(wd / "CLAUDE.md")]
    else:
        cmd += ["--setting-sources", "project"]
    if a.model:
        cmd += ["--model", a.model]
    if a.effort:
        cmd += ["--effort", a.effort]
    if a.max_usd:
        cmd += ["--max-budget-usd", str(a.max_usd)]

    if getattr(a, "sandbox", False):
        cmd = sandbox(wd, arm) + cmd
    t0 = time.monotonic()
    p = subprocess.run(cmd, cwd=wd, env=arm_env(bin_dir, arm), capture_output=True, text=True, check=False,
                       timeout=a.timeout)
    out = {"seconds": round(time.monotonic() - t0, 1), "tool_calls": 0, "tools": {},
           "answer": "", "exit": p.returncode}
    for line in p.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            out["model_id"] = ev.get("model", "")
        elif ev.get("type") == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    out["tool_calls"] += 1
                    out["tools"][block["name"]] = out["tools"].get(block["name"], 0) + 1
                    if block["name"] == "Bash":   # to find where extra turns go
                        out.setdefault("commands", []).append(str(block.get("input", {}).get("command", ""))[:200])
        elif ev.get("type") == "result":
            u = ev.get("usage", {})
            out.update(
                answer=ev.get("result") or "",
                cost_usd=ev.get("total_cost_usd", 0.0),
                turns=ev.get("num_turns", 0),
                input_tokens=u.get("input_tokens", 0),
                cache_creation_tokens=u.get("cache_creation_input_tokens", 0),
                cache_read_tokens=u.get("cache_read_input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                is_error=ev.get("is_error", False),
            )
    out["tokens"] = sum(out.get(k, 0) for k in
                        ("input_tokens", "cache_creation_tokens", "cache_read_tokens", "output_tokens"))
    if p.returncode and not out["answer"]:
        out["stderr"] = p.stderr[-2000:]
    return out


class Stop(Exception):
    """The session never really ran (usage limit, auth, network): stop, record nothing."""


def _checked(out: dict) -> dict:
    # The limit can also cut a session half way: tokens were spent, the "answer" is the notice.
    cut = out.get("is_error") and "hit your" in str(out.get("answer", ""))
    if out["tokens"] == 0 or cut:
        why = (out.get("answer") or out.get("stderr") or f"exit {out['exit']}").strip()[:300]
        raise Stop(why)
    return out


def run(tasks: list[dict], a: argparse.Namespace) -> Path:
    """Run (or resume) a benchmark. Every finished session is appended to results.jsonl at
    once, so stopping at any point loses at most the session in progress."""
    if a.resume:
        out_dir = a.resume.resolve()
        meta = json.loads((out_dir / "meta.json").read_text())
        a.arm, a.model, a.bare, a.init_arg = meta["arms"], meta["model"], meta["bare"], meta["init_args"]
        a.cg = meta.get("cg", False)
        a.effort = meta.get("effort")
        a.sandbox = meta.get("sandbox", False)   # older runs had none
        meta["tasks"] = list(dict.fromkeys(meta["tasks"] + [t["id"] for t in tasks]))
        a.reps = meta["reps"] = max(meta["reps"], a.reps or 0)
    else:
        if not a.arm:
            raise SystemExit("--arm is required for a new run (or use --resume)")
        a.reps = a.reps or 5
        a.sandbox = bool(shutil.which("bwrap"))
        if not a.sandbox:
            print("WARNING: no bwrap: sessions can read this user's notes and projects", flush=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_dir = HERE / "runs" / stamp
        out_dir.mkdir(parents=True)
        meta = {"model": a.model, "effort": a.effort, "reps": a.reps, "arms": a.arm, "bare": a.bare,
                "init_args": a.init_arg, "cg": a.cg, "sandbox": a.sandbox, "tasks": [t["id"] for t in tasks], "started": stamp}
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    scratch = Path(a.workdir or (Path(tempfile.gettempdir()) / "cognoia-bench")) / meta["started"]
    leak = _inherited_instructions(scratch)
    if leak:
        sys.exit(f"workdir {scratch} sits under {leak}: Claude Code would load it into every arm. "
                 "Use a --workdir outside any project.")
    arms = [(s.split("=", 1) + [None])[:2] for s in a.arm]

    results = out_dir / "results.jsonl"
    done = set()
    if results.exists():
        done = {(r["task"], r["arm"], r["rep"]) for r in map(json.loads, results.read_text().splitlines()) if r}
    done |= {tuple(x) for x in meta.get("timeouts", [])}   # a retry would count the arm twice
    todo = [(rep, t, arm, b) for rep in range(a.reps) for t in tasks for arm, b in arms  # arms interleaved
            if (t["id"], arm, rep) not in done]
    if a.max_sessions:
        todo = todo[:a.max_sessions]
    print(f"{out_dir.name}: {len(done)} done, running {len(todo)} now", flush=True)

    for n, (rep, t, arm, bin_dir) in enumerate(todo, 1):
        tpl = template(scratch / "templates", t["repo"], arm, bin_dir, a.init_arg or [], t.get("seed", ""))
        wd = scratch / f"{t['id']}-{arm}-{rep}"
        shutil.rmtree(wd, ignore_errors=True)   # leftover of an interrupted session
        shutil.rmtree(wd.with_name(wd.name + "-claude-projects"), ignore_errors=True)
        workspace(tpl, wd, arm, bin_dir)
        rec = {"task": t["id"], "kind": t.get("kind", ""), "arm": arm, "rep": rep}
        try:
            if t.get("setup_prompt"):   # e.g. session 1 saves a decision, session 2 asks why
                rec["setup"] = _checked(claude_session(t["setup_prompt"], wd, arm, bin_dir, a))
            prompt = f"/cg {t['prompt']}" if a.cg and arm not in PLAIN_ARMS else t["prompt"]
            rec.update(_checked(claude_session(prompt, wd, arm, bin_dir, a)))
        except subprocess.TimeoutExpired:
            # Not graded (no token count), but kept in meta: a hang is part of the result.
            meta.setdefault("timeouts", []).append([t["id"], arm, rep])
            (out_dir / "meta.json").write_text(json.dumps(meta, indent=2))
            print(f"[{n}/{len(todo)}] {t['id']} {arm} rep{rep}: TIMEOUT after {a.timeout} s", flush=True)
            continue
        except Stop as e:
            print(f"\nSTOPPED before {t['id']} {arm} rep{rep}: {e}\n"
                  f"Nothing was recorded for it. Continue later with: --resume {out_dir}", flush=True)
            break
        rec["correct"] = is_correct(t, rec["answer"], wd)
        if "check_cmd" in t:   # keep why a build/modify run failed, and what it changed
            if not rec["correct"]:
                p = subprocess.run(t["check_cmd"], shell=True, cwd=wd, env=_cmd_env(),
                                   capture_output=True, text=True, timeout=600, check=False)
                rec["check_note"] = (p.stdout + p.stderr).strip()[-500:]
            diffs = out_dir / "diffs"
            diffs.mkdir(exist_ok=True)
            (diffs / f"{wd.name}.diff").write_text(
                subprocess.run(["git", "diff"], cwd=wd, capture_output=True, text=True, check=False).stdout,
                encoding="utf-8")
        with results.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"[{n}/{len(todo)}] {t['id']} {arm} rep{rep}: "
              f"{'OK ' if rec['correct'] else 'BAD'} {rec['tokens']} tok "
              f"~${rec.get('cost_usd', 0):.3f} {rec['tool_calls']} tools {rec['seconds']} s", flush=True)
        if not a.keep:
            shutil.rmtree(wd, ignore_errors=True)
            shutil.rmtree(wd.with_name(wd.name + "-claude-projects"), ignore_errors=True)
    if results.exists():
        summary([out_dir])
    return out_dir


# ---------- report ----------

def _stats(rows: list[dict]) -> dict:
    ok = [r for r in rows if r["correct"]]
    tok = [r["tokens"] + r.get("setup", {}).get("tokens", 0) for r in rows]
    return {
        "runs": len(rows),
        "correct": f"{len(ok)}/{len(rows)}",
        "tok/correct": round(sum(tok) / len(ok)) if ok else None,
        "tok mean": round(statistics.mean(tok)),
        "tok sd": round(statistics.stdev(tok)) if len(tok) > 1 else 0,
        "usd/correct": round(sum(r.get("cost_usd", 0) for r in rows) / len(ok), 4) if ok else None,
        "tools mean": round(statistics.mean(r["tool_calls"] for r in rows), 1),
        "sec mean": round(statistics.mean(r["seconds"] for r in rows), 1),
    }


def _table(title: str, groups: dict[str, list[dict]]) -> str:
    rows = {k: _stats(v) for k, v in groups.items()}
    cols = list(next(iter(rows.values())).keys())
    lines = [f"### {title}", "", "| | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    lines += [f"| {k} | " + " | ".join(str(s[c]) for c in cols) + " |" for k, s in rows.items()]
    return "\n".join(lines) + "\n"


def regrade(tasks: list[dict], out_dir: Path) -> int:
    """Grade the stored answers again with the current `expect`/`reject` patterns (no sessions).

    For a pattern that was wrong, not for changed code: `check_cmd` tasks need their workspace
    and are left as they are. The old results are kept as results.jsonl.bak.
    """
    by_id = {t["id"]: t for t in tasks}
    path = out_dir / "results.jsonl"
    recs = [json.loads(line) for line in path.read_text().splitlines() if line]
    changed = 0
    for r in recs:
        t = by_id.get(r["task"])
        if t is None or "check_cmd" in t:
            continue
        now = is_correct(t, r.get("answer") or "")
        if now != r.get("correct"):
            changed += 1
            r["correct"] = now
    shutil.copyfile(path, path.with_suffix(".jsonl.bak"))
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
    print(f"{changed} of {len(recs)} answers changed grade")
    summary([out_dir])
    return 0


def summary(out_dirs: list[Path]) -> None:
    """Print the summary of one or more run dirs. With a single dir it also writes
    `summary.md` there, as before; with several, results are summed into one printed
    summary and no summary.md is written anywhere."""
    recs: list[dict] = []
    metas = []
    for d in out_dirs:
        metas.append(json.loads((d / "meta.json").read_text()))
        recs += [json.loads(line) for line in (d / "results.jsonl").read_text().splitlines() if line]
    meta = metas[0]
    timeouts = [t for m in metas for t in m.get("timeouts", [])]
    by_arm: dict[str, list[dict]] = {}
    for r in recs:
        by_arm.setdefault(r["arm"], []).append(r)
    title = (f"# Agentic benchmark {meta['started']}" if len(out_dirs) == 1
             else "# Agentic benchmark " + " + ".join(str(d) for d in out_dirs))
    md = [title, "",
          (f"model={meta['model']} ({', '.join(sorted({r['model_id'] for r in recs if r.get('model_id')})) or '?'}) "
           f"effort={meta.get('effort') or 'default'} reps={meta['reps']} bare={meta['bare']} "
           f"arms={', '.join(meta['arms'])}"), "",
          "tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.",
          "Tokens count cache reads too, so they do not depend on run order. usd does: the first",
          "session of a part pays to write the prompt cache, the next ones read it cheaply.", "",
          _table("All tasks", by_arm)]
    if timeouts:
        md.insert(3, "Sessions that hit --timeout, not counted above: "
                  + ", ".join(f"{t} {arm} rep{rep}" for t, arm, rep in timeouts) + "\n")
    for task in dict.fromkeys(r["task"] for r in recs):
        md.append(_table(task, {arm: [r for r in rs if r["task"] == task] for arm, rs in by_arm.items()}))
    text = "\n".join(md)
    if len(out_dirs) == 1:
        (out_dirs[0] / "summary.md").write_text(text, encoding="utf-8")
    print("\n" + text)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("tasks", type=Path)
    r = sub.add_parser("run")
    r.add_argument("tasks", type=Path)
    r.add_argument("--arm", action="append", help="required for a new run")
    r.add_argument("--resume", type=Path, help="runs/<stamp> to continue (keeps its arms/model)")
    r.add_argument("--max-sessions", type=int, help="run at most N sessions now, then stop")
    r.add_argument("--reps", type=int, help="default 5; with --resume, the run's own")
    r.add_argument("--model")
    r.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    r.add_argument("--max-usd", type=float, help="per-session spend cap")
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--only", action="append", help="task ids to run")
    r.add_argument("--workdir", help="scratch dir (default <tmp>/cognoia-bench; must not sit under a project)")
    r.add_argument("--keep", action="store_true", help="keep each run's workspace")
    r.add_argument("--bare", action="store_true")
    r.add_argument("--cg", action="store_true",
                   help="Cognoia arms get the question as `/cg <question>` (the command `cognoia setup` writes; "
                        "for locate/flow questions, not build/modify)")
    r.add_argument("--init-arg", action="append", help="extra `cognoia init` arg, e.g. --init-arg=--no-vec")
    s = sub.add_parser("summary", help="one dir as before; several dirs are summed, no summary.md written")
    s.add_argument("run_dirs", type=Path, nargs="+", help="run dir(s) to summarize")
    g = sub.add_parser("regrade", help="grade stored answers again after fixing a task's patterns")
    g.add_argument("tasks", type=Path)
    g.add_argument("run_dir", type=Path)
    a = ap.parse_args()

    if a.cmd == "summary":
        summary(a.run_dirs)
        return 0
    tasks = load_tasks(a.tasks)
    if a.cmd == "regrade":
        return regrade(tasks, a.run_dir)
    if a.cmd == "validate":
        return validate(tasks)
    if a.only:  # exact ids or prefixes, e.g. --only rumen-
        tasks = [t for t in tasks if any(t["id"] == o or t["id"].startswith(o) for o in a.only)]
    if validate(tasks):
        print("fix the tasks before spending API", file=sys.stderr)
        return 1
    run(tasks, a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
