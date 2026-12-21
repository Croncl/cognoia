"""External sources: another repository, folder, gitingest dump or large file as its own graph.

A source is indexed like a project (same extraction, same tools) but its data lives under
`sources_home()/<name>/`, never in the tree it reads and never mixed with the project's graph
(ADR-054). By default only the graph and full-text search are built: vectors are added later,
folder by folder (`embed_source_folder`), since a large tree takes hours on a CPU.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from cognoia.config import CognoiaConfig, load_config, register_data_dir, save_config

if TYPE_CHECKING:
    from cognoia.ast_engine.indexer import IndexSummary
    from cognoia.memory_engine.embeddings import EmbedderProtocol

SOURCE_FILE = "source.json"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
GIT_URL_RE = re.compile(r"^(https?://|git://|ssh://|git@)[^\s]+$")
# gitingest dumps separate files with a FILE: header between two rules of `=` signs.
_GITINGEST_HEADER = re.compile(r"^={16,}\n(FILE|SYMLINK): (.+?)\n={16,}\n", re.MULTILINE)


class SourceError(ValueError):
    """A source name, origin or dump that cannot be used."""


@dataclass
class Source:
    """One ingested external source: what the user gave, the tree indexed and the folders with vectors."""

    name: str
    origin: str  # what the user gave: a path, a git URL or a file
    kind: str  # "path" | "git" | "gitingest" | "file"
    root: str  # the tree that is indexed
    vec_folders: list[str] = field(default_factory=list)  # folders given vectors, redone on update

    @property
    def home(self) -> Path:
        """The source's folder under the shared sources home (metadata, tree, data, jobs)."""
        return sources_home() / self.name

    @property
    def data_dir(self) -> Path:
        """Where the source's graph, config and database live, kept out of the indexed tree."""
        return self.home / "data"

    @property
    def root_path(self) -> Path:
        """The tree that is indexed: the source's own tree, or the user's folder read in place."""
        return Path(self.root)


def sources_home() -> Path:
    """Where sources live, shared by every project: `$COGNOIA_SOURCES_DIR` or the XDG data dir."""
    env = os.environ.get("COGNOIA_SOURCES_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "cognoia" / "sources"


def _check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise SourceError(f"invalid source name {name!r}: use letters, digits, '.', '_' or '-'")
    return name


def default_name(origin: str) -> str:
    """`https://github.com/redis/redis.git` → `redis`; `/x/linux/` → `linux`; `dump.txt` → `dump`."""
    tail = origin.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    tail = tail.removesuffix(".git")
    tail = Path(tail).stem if Path(origin).is_file() else tail
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", tail).strip("-.") or "source"
    return cleaned[:64]


def load_source(name: str) -> Source:
    """The source's saved metadata; `SourceError` lists the known sources when the name is unknown."""
    path = sources_home() / _check_name(name) / SOURCE_FILE
    if not path.is_file():
        known = ", ".join(s.name for s in list_sources()) or "none"
        raise SourceError(f"unknown source {name!r} (ingested sources: {known})")
    return Source(**json.loads(path.read_text(encoding="utf-8")))


def list_sources() -> list[Source]:
    """Every ingested source's metadata, sorted by name; unreadable entries are skipped."""
    home = sources_home()
    if not home.is_dir():
        return []
    out = []
    for meta in sorted(home.glob(f"*/{SOURCE_FILE}")):
        try:
            out.append(Source(**json.loads(meta.read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError):
            continue
    return out


def open_source(name: str) -> Source:
    """Load a source and point Cognoia's data paths for its tree at the source's data dir."""
    src = load_source(name)
    if not src.root_path.is_dir():
        raise SourceError(f"source {name!r}: its tree {src.root} no longer exists; ingest it again")
    register_data_dir(src.root_path, src.data_dir)
    return src


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def _git_clone(url: str, dest: Path) -> None:
    """Shallow clone; a clone already there of the same URL is fast-forwarded instead (a large
    repository is not downloaded again on every update)."""
    if (dest / ".git").exists() and _git("remote", "get-url", "origin", cwd=dest).stdout.strip() == url:
        fetched = _git("fetch", "--depth", "1", "--quiet", "origin", cwd=dest)
        if fetched.returncode == 0 and _git("reset", "--hard", "--quiet", "FETCH_HEAD", cwd=dest).returncode == 0:
            return
    if dest.exists():
        shutil.rmtree(dest)
    proc = subprocess.run(
        ["git", "clone", "--depth", "1", "--quiet", "--", url, str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SourceError(f"git clone failed: {proc.stderr.strip()[:500]}")


def _safe_rel(rel: str) -> Path | None:
    """A relative path from a dump, or None when it would leave the tree."""
    rel = rel.strip().replace("\\", "/")
    p = Path(rel)
    if not rel or p.is_absolute() or ".." in p.parts or rel.startswith("~"):
        return None
    return p


def unpack_gitingest(text: str, dest: Path) -> int:
    """Write the files of a gitingest dump under `dest`; return how many were written."""
    matches = list(_GITINGEST_HEADER.finditer(text))
    if not matches:
        raise SourceError("not a gitingest dump: no 'FILE: <path>' headers between '=' rules")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    written = 0
    for i, m in enumerate(matches):
        if m.group(1) != "FILE":
            continue
        rel = _safe_rel(m.group(2))
        if rel is None:
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end() : end]
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        # the dump adds blank lines between files: trailing newlines are normalized to one
        target.write_text(body.rstrip("\n") + "\n" if body.strip() else "", encoding="utf-8")
        written += 1
    return written


def _looks_like_gitingest(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = fh.read(200_000)
    except OSError:
        return False
    return _GITINGEST_HEADER.search(head) is not None


def prepare_source(origin: str, name: str | None = None) -> Source:
    """Create or update the source's tree and metadata (no indexing)."""
    name = _check_name(name or default_name(origin))
    home = sources_home() / name
    home.mkdir(parents=True, exist_ok=True)
    tree = home / "tree"
    local = Path(origin).expanduser()

    if GIT_URL_RE.match(origin):
        _git_clone(origin, tree)
        src = Source(name, origin, "git", str(tree))
    elif local.is_dir():
        src = Source(name, str(local.resolve()), "path", str(local.resolve()))
    elif local.is_file():
        if _looks_like_gitingest(local):
            unpack_gitingest(local.read_text(encoding="utf-8", errors="replace"), tree)
            src = Source(name, str(local.resolve()), "gitingest", str(tree))
        else:
            if tree.exists():
                shutil.rmtree(tree)
            tree.mkdir(parents=True)
            shutil.copy2(local, tree / local.name)
            src = Source(name, str(local.resolve()), "file", str(tree))
    else:
        raise SourceError(f"{origin!r} is not a folder, a file or a git URL (https://, git@, ssh://)")

    if (home / SOURCE_FILE).is_file():
        try:
            src.vec_folders = load_source(name).vec_folders
        except (SourceError, TypeError, ValueError):
            pass
    src.data_dir.mkdir(parents=True, exist_ok=True)
    _save_source(src)
    register_data_dir(src.root_path, src.data_dir)
    if not (src.data_dir / "config.toml").exists():
        # graph and full-text search only; vectors are asked for per folder
        save_config(src.root_path, CognoiaConfig(use_vec=False))
    return src


def remove_source(name: str) -> Source:
    """Delete the source's whole home (tree, data, metadata); return the removed `Source`."""
    src = load_source(name)
    shutil.rmtree(src.home)
    return src


def source_config(src: Source) -> CognoiaConfig:
    """Point Cognoia's data paths at the source's data dir and load its own config."""
    register_data_dir(src.root_path, src.data_dir)
    return load_config(src.root_path)


def _save_source(src: Source) -> None:
    (src.home / SOURCE_FILE).write_text(json.dumps(asdict(src), indent=2), encoding="utf-8")


def index_source(src: Source, *, full: bool = False) -> IndexSummary:
    """Build or update the source's graph and full-text search (phase 1 only, no vectors)."""
    from cognoia.ast_engine.indexer import index_repository

    cfg = source_config(src)
    return index_repository(src.root_path, full=full, enable_vec=False, cfg=cfg)


def embed_source_folder(
    src: Source,
    folder: str = "",
    *,
    embedder: EmbedderProtocol | None = None,
    low_priority: bool = True,
    on_chunk: Callable[[int, int], None] | None = None,
) -> dict[str, int]:
    """Add vectors for the symbols under `folder` ("" = the whole source).

    Resumable: each chunk is committed with its text key, so a run that is stopped keeps its
    work and the next one only encodes what is left. `low_priority` lowers the process's CPU
    priority (nice 10) so the machine stays usable meanwhile.
    """
    from cognoia.ast_engine.indexer import embed_code_nodes
    from cognoia.git_bridge.diff import get_git_context
    from cognoia.memory_engine.embeddings import get_embedder
    from cognoia.storage.db import CognoiaDB

    cfg = source_config(src)
    if not cfg.use_vec:  # from now on queries on this source also search by meaning
        cfg.use_vec = True
        save_config(src.root_path, cfg)
    active = embedder if embedder is not None else get_embedder(cfg, require_vec=True)
    if low_priority and hasattr(os, "nice") and os.nice(0) < 10:
        try:
            os.nice(10 - os.nice(0))
        except OSError:
            pass
    branch = get_git_context(src.root_path).branch
    with CognoiaDB(src.root_path, config=cfg, enable_vec=True) as db:
        candidates = db.code_texts_for_branch(branch, folder)
        if not candidates:
            raise SourceError(f"no indexed symbols under {folder!r} in source {src.name!r}")
        reused = embed_code_nodes(db, cfg, active, candidates, on_chunk=on_chunk)
        db.prune_orphan_code_vectors()
        db.commit_structure()
        done, total = db.count_code_vectors(branch, folder)
    folder_key = folder.strip().strip("/")
    if folder_key not in src.vec_folders:
        src.vec_folders.append(folder_key)
        _save_source(src)
    return {"symbols": total, "with_vectors": done, "reused": reused, "encoded": len(candidates) - reused}


# --- Background jobs (MCP): the agent starts an ingest and gets an answer while it runs. ---

JOB_FILE = "job.json"
JOB_LOG = "job.log"


def _job_path(name: str) -> Path:
    return sources_home() / _check_name(name) / JOB_FILE


def _write_job(name: str, **state) -> None:
    path = _job_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def job_status(name: str) -> dict | None:
    """The last background job of a source: running, done (with its numbers) or failed."""
    path = _job_path(name)
    if not path.is_file():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if state.get("state") == "running" and not _pid_alive(int(state.get("pid", 0))):
        state["state"] = "failed"
        state["error"] = f"the job stopped without finishing (log: {path.parent / JOB_LOG})"
    return state


def run_job(origin: str, name: str, vec_folder: str = "", mode: str = "add") -> None:
    """Body of a background job: ingest (or update) a source and add vectors, or (mode "vec")
    only add vectors to a folder of a source already indexed."""
    _write_job(name, state="running", pid=os.getpid(), origin=origin, vec_folder=vec_folder)
    if hasattr(os, "nice"):
        try:
            os.nice(10)  # the machine stays usable while a large source is indexed
        except OSError:
            pass
    try:
        result: dict = {}
        if mode == "vec":
            src = open_source(name)
            folders = [vec_folder or "."]
        else:
            src = prepare_source(origin, name)
            summary = index_source(src)
            result = {"nodes": summary.nodes_total, "edges": summary.edges_total, "files": summary.files_indexed}
            folders = [*src.vec_folders, *([vec_folder] if vec_folder else [])]
        for folder in folders:
            res = embed_source_folder(src, "" if folder == "." else folder)
            result[f"vectors:{folder or '.'}"] = f"{res['with_vectors']}/{res['symbols']}"
        _write_job(name, state="done", pid=os.getpid(), origin=origin, **result)
    except Exception as exc:  # the state file is the only report a detached job has
        _write_job(name, state="failed", pid=os.getpid(), origin=origin, error=f"{type(exc).__name__}: {exc}")
        raise


def start_job(origin: str, name: str | None = None, vec_folder: str = "", mode: str = "add") -> str:
    """Run `run_job` in a detached process at low priority; return the source name."""
    import sys

    name = _check_name(name or default_name(origin))
    state = job_status(name)
    if state and state.get("state") == "running":
        return name
    home = sources_home() / name
    home.mkdir(parents=True, exist_ok=True)
    code = "import sys; from cognoia.sources import run_job; run_job(*sys.argv[1:])"
    with (home / JOB_LOG).open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(  # fixed interpreter and code; origin is only an argv item
            [sys.executable, "-c", code, origin, name, vec_folder, mode],
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    _write_job(name, state="running", pid=proc.pid, origin=origin, vec_folder=vec_folder)
    return name


def sources_action(action: str, *, origin: str = "", name: str = "", folder: str = "") -> dict:
    """The `sources` MCP tool: start jobs and report on them without blocking the agent."""
    action = (action or "list").strip().lower()
    if action == "list":
        out = []
        for src in list_sources():
            job = job_status(src.name) or {}
            out.append({"name": src.name, "kind": src.kind, "origin": src.origin,
                        "vectors_in": src.vec_folders, "job": job.get("state", "done")})
        return {"sources": out, "hint": "query with query_brain/inspect_context(source=name)"}
    if action == "add":
        if not origin:
            raise SourceError("add needs origin: a folder, git URL, gitingest .txt or file path")
        started = start_job(origin, name or None, folder)
        return {"name": started, "state": "running",
                "hint": f"indexing in the background (seconds for a small repo, longer for a large one); "
                        f"sources(action='status', name='{started}') tells when it is ready"}
    if action == "status":
        state = job_status(_check_name(name)) if name else None
        if state is None:
            load_source(name)  # raises with the list of known sources when the name is wrong
            return {"name": name, "state": "done"}
        return {"name": name, **{k: v for k, v in state.items() if k != "pid"}}
    if action == "vec":
        src = load_source(name)
        started = start_job(src.origin, src.name, folder or ".", mode="vec")
        return {"name": started, "state": "running", "folder": folder or ".",
                "hint": "adding vectors in the background at low priority; check with action='status'"}
    raise SourceError(f"unknown action {action!r}: add | status | list | vec")
