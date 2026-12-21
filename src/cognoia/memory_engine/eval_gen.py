"""Generate retrieval eval questions from the project's own code and memories (ADR-064).

A hand-written eval set stays small (the Cognoia repo had 22 questions), so differences
between retrieval modes or embedding backends drown in noise. This module samples symbols
and memories and asks a local LLM (Ollama) for the question a developer would type when
looking for each one, without knowing its name:

    {"query": "como listar memórias filtrando por status e ramo?",
     "expect": ["memory_store.py::MemoryStore.list_memories"], "scope": "code", "source": "llm:qwen3.5:4b"}

Why an LLM and not the docstring: the FTS index holds each symbol's body, docstring included,
so a question copied from the docstring would favour lexical search unfairly. The prompt
forbids identifiers, and `leaks()` drops any question that still contains the symbol name, a
code-shaped word from the snippet or the file stem.

Deterministic for a given seed, model and index: the sample order is a hash of the seed and
the id, and the model runs at temperature 0 with a fixed seed. Everything stays local; the
only network call is to the Ollama server (`OLLAMA_HOST`, default http://localhost:11434).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cognoia.storage.db import CognoiaDB

from cognoia.ast_engine.roles import path_role
from cognoia.memory_engine.evaluation import EvalCase

DEFAULT_MODEL = "qwen3.5:4b"
_CODE_KINDS = ("function", "method", "class")
_MIN_LINES = 4  # one-liners give vague questions
_MAX_SNIPPET_LINES = 60
_MAX_MEMORY_CHARS = 1500
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[a-z0-9][A-Z]")

_LANG = {"pt": "português", "en": "English"}

_CODE_PROMPT = {
    "pt": (
        "Abaixo está um trecho de código de um projeto. Escreva UMA pergunta curta (até 15 palavras), em "
        "português, que um desenvolvedor faria ao procurar este código sem saber o nome dele. Descreva o que o "
        "código faz ou para que serve. NÃO use nomes de funções, classes, variáveis, arquivos nem palavras em "
        'formato de código. Responda só JSON: {"question": "..."}'
    ),
    "en": (
        "Below is a code snippet from a project. Write ONE short question (at most 15 words), in English, that a "
        "developer would ask when looking for this code without knowing its name. Describe what the code does or "
        "what it is for. Do NOT use function, class, variable or file names, nor code-shaped words. "
        'Answer only JSON: {"question": "..."}'
    ),
}

_MEMORY_PROMPT = {
    "pt": (
        "Abaixo está uma nota de projeto (uma decisão, causa de bug ou cuidado). Escreva UMA pergunta curta (até "
        "15 palavras), em português, que alguém faria e que esta nota responde. Use suas próprias palavras: não "
        'copie o título nem nomes de código. Responda só JSON: {"question": "..."}'
    ),
    "en": (
        "Below is a project note (a decision, bug cause or caveat). Write ONE short question (at most 15 words), in "
        "English, that someone would ask and that this note answers. Use your own words: do not copy the title or "
        'code names. Answer only JSON: {"question": "..."}'
    ),
}


class LLMUnavailable(RuntimeError):
    """The Ollama server or the model cannot be reached."""


@dataclass
class Target:
    expect: str  # what `_first_relevant_rank` matches: "file.py::Symbol" or a memory title
    scope: str  # code | memory
    text: str  # what the model sees
    name: str  # for the leak filter (symbol name or memory title)
    stem: str = ""  # file stem, for the leak filter


def _order_key(seed: int, ident: str) -> str:
    return hashlib.sha1(f"{seed}:{ident}".encode()).hexdigest()


def code_targets(db: CognoiaDB, repo_root: Path, branch: str, *, seed: int = 0) -> Iterator[Target]:
    """Functions, methods and classes outside tests and examples, in seed order."""
    rows = db.struct_conn.execute(
        f"""
        SELECT n.id, n.name, n.kind, n.start_line, n.end_line, f.path
        FROM code_nodes n JOIN files f ON f.id = n.file_id
        WHERE n.branch = ? AND f.kind = 'code' AND n.kind IN ({",".join("?" * len(_CODE_KINDS))})
        """,
        (branch, *_CODE_KINDS),
    ).fetchall()
    cache: dict[str, list[str]] = {}
    for r in sorted(rows, key=lambda r: _order_key(seed, r["id"])):
        path, start, end = r["path"], r["start_line"], r["end_line"]
        if not start or not end or end - start + 1 < _MIN_LINES:
            continue
        p = PurePosixPath(path)
        if path_role(path) == "test" or {"examples", "example", "benchmarks", "vendor"} & set(p.parts):
            continue
        if path not in cache:
            try:
                cache[path] = (repo_root / path).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                cache[path] = []
        lines = cache[path][start - 1 : min(end, start - 1 + _MAX_SNIPPET_LINES)]
        if not lines:
            continue
        symbol = r["id"].split("::", 1)[1] if "::" in r["id"] else r["name"]
        yield Target(
            expect=f"{p.name}::{symbol}",
            scope="code",
            text="\n".join(lines),
            name=r["name"],
            stem=p.stem,
        )


def memory_targets(db: CognoiaDB, *, seed: int = 0) -> Iterator[Target]:
    """Active memories, in seed order. Session handoffs are skipped: they summarize, not answer."""
    mems = [m for m in db.list_memories(statuses=["active"]) if m.kind != "session_summary"]
    for m in sorted(mems, key=lambda m: _order_key(seed, m.id)):
        yield Target(
            expect=m.title,
            scope="memory",
            text=f"{m.title}\n\n{m.body[:_MAX_MEMORY_CHARS]}",
            name=m.title,
        )


def _code_words(text: str) -> set[str]:
    """Identifiers in the snippet that look like code: snake_case, camelCase or dotted."""
    return {
        w.lower()
        for w in _IDENT.findall(text)
        if len(w) >= 4 and ("_" in w.strip("_") or _CAMEL.search(w))
    }


def leaks(question: str, target: Target) -> bool:
    """True when the question gives away the answer by name."""
    q = question.lower()
    words = {w.lower() for w in _IDENT.findall(question)}
    if target.scope == "memory":
        return target.name.lower() in q or bool(words & _code_words(target.text))
    if target.name.lower() in words or (target.stem and target.stem.lower() in words and len(target.stem) > 3):
        return True
    return bool(words & _code_words(target.text))


def ollama_ask(model: str, prompt: str, *, host: str | None = None, timeout: float = 300) -> str:
    """One deterministic chat turn; returns the `question` field of the JSON answer."""
    base = (host or os.environ.get("OLLAMA_HOST") or "http://localhost:11434").rstrip("/")
    if not base.startswith("http"):
        base = f"http://{base}"
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "format": "json",
        "think": False,
        "options": {"temperature": 0, "seed": 0, "num_ctx": 4096},
    }
    req = urllib.request.Request(
        f"{base}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.load(resp)
    except urllib.error.HTTPError as exc:
        raise LLMUnavailable(f"Ollama answered {exc.code} for model '{model}': {exc.read()[:200]!r}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise LLMUnavailable(f"Cannot reach Ollama at {base}: {exc}") from exc
    content = (out.get("message") or {}).get("content") or ""
    try:
        q = json.loads(content).get("question", "")
    except (json.JSONDecodeError, AttributeError):
        q = content
    return " ".join(str(q).split())


def generate_cases(
    targets: Iterator[Target],
    n: int,
    *,
    ask: Callable[[str], str],
    lang: str = "pt",
    skip: set[str] | None = None,
    on_case: Callable[[EvalCase | None, Target], None] | None = None,
    max_tries: int | None = None,
) -> list[EvalCase]:
    """Ask for one question per target until `n` pass the leak filter.

    `skip` holds expects already in the set (so a rerun with `--append` adds new targets).
    `max_tries` bounds the model calls (default 3n), so a model that keeps leaking cannot loop forever.
    """
    if lang not in _LANG:
        raise ValueError(f"Unknown language '{lang}'. Choose from: {', '.join(_LANG)}")
    skip = {s.lower() for s in (skip or set())}
    out: list[EvalCase] = []
    tries = 0
    limit = max_tries if max_tries is not None else 3 * n
    for t in targets:
        if len(out) >= n or tries >= limit:
            break
        if t.expect.lower() in skip:
            continue
        tries += 1
        head = _CODE_PROMPT[lang] if t.scope == "code" else _MEMORY_PROMPT[lang]
        question = ask(f"{head}\n\n```\n{t.text}\n```")
        words = question.split()
        if len(words) < 3 or len(words) > 30 or leaks(question, t):
            if on_case:
                on_case(None, t)
            continue
        case = EvalCase(query=question, expect=[t.expect], scope=t.scope)
        skip.add(t.expect.lower())
        out.append(case)
        if on_case:
            on_case(case, t)
    return out


def write_cases(path: Path, cases: list[EvalCase], *, source: str, append: bool, header: str) -> None:
    """Write one JSON case per line (query, expect, scope, source).

    With `append` and an existing file the rows are appended; otherwise the file is
    rewritten from scratch. The `// header` comment line is only written when the file
    starts fresh, so appending never duplicates it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append and path.exists() else "w"
    with path.open(mode, encoding="utf-8") as f:
        if mode == "w":
            f.write(f"// {header}\n")
        for c in cases:
            row = {"query": c.query, "expect": c.expect, "scope": c.scope, "source": source}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
