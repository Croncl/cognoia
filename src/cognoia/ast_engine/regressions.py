"""What a change made worse in the architecture: new cycles between files, new layer violations.

The diagnostics of `architecture` list everything a project has, and in a real one that list is
long and old, so nobody acts on it. Compared with a base, only what the change brought is left
(ADR-092). Replayed over the 176 commits of this repository it names four cycles, all real, each
on the commit that brought it in; the first two were noticed and undone 4 and 8 days later.

The base is a commit, whose graph is built from Git in a temporary folder (no vectors) and kept
by SHA, or the graph as it was when the agent's session started.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

import networkx as nx
import pygit2

from cognoia.ast_engine.architecture import _assign_layers
from cognoia.ast_engine.detect import classify_file
from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.impact import changed_lines
from cognoia.ast_engine.indexer import EDGE_RULES_VERSION, index_repository
from cognoia.config import CognoiaConfig, load_config
from cognoia.git_bridge.diff import get_git_context, open_repository
from cognoia.storage.db import CognoiaDB

# (file, file it depends on) -> one link behind it: "run_service -> save_item"
FileEdges = dict[tuple[str, str], str]

_EDGE_TYPES = ("CALLS", "IMPORTS", "INHERITS", "IMPLEMENTS", "CELL_USES")
_CACHE_PREFIX = f"file_edges:{EDGE_RULES_VERSION}:"
_CACHE_KEPT = 4
MAX_AUTO_FILES = 3000  # hand-ins and hooks do not build the graph of a larger base by themselves
MAX_AUTO_EDGES = 200_000


@dataclass(frozen=True)
class Finding:
    """One thing the change made worse, and the link that did it."""

    kind: str  # 'cycle' | 'layer'
    src: str
    dst: str
    link: str
    path: tuple[str, ...] = ()  # cycle: the way back from `dst` to `src`

    def __str__(self) -> str:
        if self.kind == "layer":
            return f"new layer violation: {self.src} uses {self.dst}, a layer above it ({self.link})"
        way = " -> ".join((self.src, *self.path))
        return f"new cycle: {way} (closed by {self.link}, in {self.src})"


def file_edges(db: CognoiaDB, branch: str) -> FileEdges:
    """Dependencies between files that the parser saw, tests left out."""
    rows = db.struct_conn.execute(
        f"""
        SELECT sf.path, df.path, s.name, d.name, e.edge_type
        FROM code_edges e
        JOIN code_nodes s ON s.id = e.src_id JOIN files sf ON sf.id = s.file_id
        JOIN code_nodes d ON d.id = e.dst_id JOIN files df ON df.id = d.file_id
        WHERE s.branch = ? AND e.confidence = 'EXTRACTED' AND sf.id != df.id
          AND e.edge_type IN ({",".join("?" * len(_EDGE_TYPES))})
        ORDER BY e.edge_type = 'IMPORTS', sf.path, s.start_line, d.start_line
        """,
        (branch, *_EDGE_TYPES),
    )
    out: FileEdges = {}
    for src, dst, src_name, dst_name, kind in rows:
        if (src, dst) not in out and not is_test_path(src) and not is_test_path(dst):
            out[(src, dst)] = f"import of {dst}" if kind == "IMPORTS" else f"{src_name} -> {dst_name}"
    return out


def _dump(edges: FileEdges) -> str:
    return json.dumps([[a, b, link] for (a, b), link in edges.items()], ensure_ascii=False)


def _load(text: str) -> FileEdges:
    return {(a, b): link for a, b, link in json.loads(text)}


def _export_tree(repo: pygit2.Repository, tree: pygit2.Tree, prefix: str, dest: Path, cfg: CognoiaConfig) -> int:
    """Write the code of a commit (what the graph needs of it) under `dest`; number of files."""
    if prefix:
        try:
            tree = repo.get(tree[prefix].id)  # type: ignore[assignment]
        except KeyError:
            return 0
    count = 0
    stack: list[tuple[str, pygit2.Tree]] = [("", tree)]
    while stack:
        base, folder = stack.pop()
        for entry in folder:
            rel = f"{base}{entry.name}"
            if entry.filemode == pygit2.GIT_FILEMODE_TREE:
                stack.append((rel + "/", repo[entry.id]))  # type: ignore[arg-type]
                continue
            kind = classify_file(rel)
            if kind is None or kind[0] not in ("code", "notebook", "config"):
                continue
            if entry.filemode not in (pygit2.GIT_FILEMODE_BLOB, pygit2.GIT_FILEMODE_BLOB_EXECUTABLE):
                continue  # a symlink or a submodule
            blob = repo[entry.id]
            if blob.size <= cfg.max_file_bytes:  # type: ignore[union-attr]
                path = dest / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(blob.data)  # type: ignore[union-attr]
                count += 1
    return count


def edges_at(db: CognoiaDB, repo_root: Path, ref: str) -> FileEdges | None:
    """File dependencies of the code as committed in `ref`, or None when there is no such commit.
    `db` keeps the last few results by SHA (a commit never changes)."""
    repo = open_repository(repo_root)
    if repo is None or repo.workdir is None:
        return None
    try:
        commit = repo.revparse_single(ref).peel(pygit2.Commit)
    except (KeyError, ValueError, pygit2.GitError):
        return None
    key = _CACHE_PREFIX + str(commit.id)
    if (cached := db.get_meta(key)) is not None:
        return _load(cached)
    prefix = repo_root.resolve().relative_to(Path(repo.workdir).resolve()).as_posix()
    cfg = load_config(repo_root)
    with tempfile.TemporaryDirectory(prefix="cognoia-base-") as tmp:
        root = Path(tmp)
        if _export_tree(repo, commit.tree, "" if prefix == "." else prefix, root, cfg):
            branch = index_repository(root, full=True, enable_vec=False, cfg=cfg).branch
            with CognoiaDB(root, config=cfg, enable_vec=False) as base_db:
                edges = file_edges(base_db, branch)
        else:
            edges = {}
    kept = [r[0] for r in db.struct_conn.execute(
        "SELECT key FROM meta WHERE key LIKE 'file_edges:%' ORDER BY rowid DESC"
    )]
    for old in kept[_CACHE_KEPT - 1 :]:
        db.delete_meta(old)
    db.set_meta(key, _dump(edges))
    db.commit_structure()
    return edges


def _components(edges: FileEdges) -> dict[str, int]:
    """File -> number of its dependency cycle (strongly connected component); -1 for none."""
    out: dict[str, int] = {}
    for i, comp in enumerate(nx.strongly_connected_components(nx.DiGraph(list(edges)))):
        out.update(dict.fromkeys(comp, i if len(comp) > 1 else -1))
    return out


def compare(
    base: FileEdges, now: FileEdges, layers: list[list[str]], changed: set[str] | None = None
) -> list[Finding]:
    """Cycles and layer violations that `now` has because of links `base` did not have.

    With `changed`, only links that touch one of those files count: an edge can also appear
    because the graph of an untouched file was resolved again."""
    added = {
        pair: link for pair, link in now.items()
        if pair not in base and (changed is None or pair[0] in changed or pair[1] in changed)
    }
    findings: list[Finding] = []
    comp_now, comp_base = _components(now), _components(base)
    graph = nx.DiGraph(list(now))
    seen: set[frozenset[str]] = set()
    for (a, b), link in sorted(added.items()):
        comp = comp_now.get(a, -1)
        if comp < 0 or comp != comp_now.get(b, -1):
            continue
        before = (comp_base.get(a, -1), comp_base.get(b, -1))
        if before[0] == before[1] >= 0:
            continue  # both were already in the same cycle
        # one line per cycle, not one per link that takes part in it
        way = tuple(nx.shortest_path(graph, b, a))
        if frozenset(way) in seen:
            continue
        seen.add(frozenset(way))
        findings.append(Finding("cycle", a, b, link, way))
    files = sorted({f for pair in added for f in pair})
    layer_of = _assign_layers(files, dict.fromkeys(files, "file"), layers)
    findings += [
        Finding("layer", a, b, link)
        for (a, b), link in sorted(added.items())
        if a in layer_of and b in layer_of and layer_of[b] < layer_of[a]
    ]
    return findings


def check_working_tree(db: CognoiaDB, branch: str, repo_root: Path, base: str = "HEAD") -> list[Finding] | None:
    """Findings of the working tree (as the graph has it) against the commit `base`."""
    before = edges_at(db, repo_root, base)
    lines = changed_lines(repo_root, base)
    if before is None or lines is None:
        return None
    return compare(before, file_edges(db, branch), load_config(repo_root).layers, set(lines))


def check_refs(repo_root: Path, base: str, ref: str, changed: set[str]) -> list[Finding] | None:
    """Findings of the commit `ref` against `base` (a quest's branch); None when not checked."""
    with CognoiaDB(repo_root, enable_vec=False) as db:
        branch = get_git_context(repo_root).branch
        if len(db.get_files_map(branch)) > MAX_AUTO_FILES:
            return None
        before, now = edges_at(db, repo_root, base), edges_at(db, repo_root, ref)
    if before is None or now is None:
        return None
    return compare(before, now, load_config(repo_root).layers, changed)


# ---- the agent's session -------------------------------------------------------------------


def _session_key(branch: str) -> str:
    return f"session_edges:{branch}"


def pin_session(db: CognoiaDB, branch: str) -> None:
    """Remember the file dependencies as a session starts, for `session_findings`."""
    size = db.struct_conn.execute("SELECT MAX(rowid) FROM code_edges").fetchone()[0] or 0
    if size > MAX_AUTO_EDGES or db.get_meta(f"edge_rules:{branch}") != EDGE_RULES_VERSION:
        db.delete_meta(_session_key(branch))
    else:
        db.set_meta(_session_key(branch), _dump(file_edges(db, branch)))
    db.commit_structure()


def session_findings(db: CognoiaDB, branch: str, repo_root: Path, changed: set[str]) -> list[Finding]:
    """What the edits since the session started made worse; nothing without a pinned base."""
    pinned = db.get_meta(_session_key(branch))
    if pinned is None or db.get_meta(f"edge_rules:{branch}") != EDGE_RULES_VERSION:
        return []
    return compare(_load(pinned), file_edges(db, branch), load_config(repo_root).layers, changed)
