"""External sources (ADR-054): their own graph, data outside the tree, queried by name."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_branch_vector_reuse import CountingEmbedder

from cognoia.agents.mcp_server import create_mcp_server
from cognoia.config import CognoiaConfig, save_config
from cognoia.git_bridge.diff import get_git_context
from cognoia.sources import (
    SourceError,
    default_name,
    embed_source_folder,
    index_source,
    list_sources,
    load_source,
    open_source,
    prepare_source,
    sources_action,
    unpack_gitingest,
)
from cognoia.storage.db import CognoiaDB

C_LIB = {
    "net/sock.c": "#include \"sock.h\"\nint sock_open(int port) {\n    return sock_bind(port);\n}\n"
    "int sock_bind(int port) {\n    return port + 1;\n}\n",
    "net/sock.h": "int sock_open(int port);\nint sock_bind(int port);\n",
    "fs/file.c": "#include \"../net/sock.h\"\nint file_send(int fd) {\n    return sock_open(fd);\n}\n",
}


@pytest.fixture(autouse=True)
def sources_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "sources-home"
    monkeypatch.setenv("COGNOIA_SOURCES_DIR", str(home))
    return home


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_folder_source_is_indexed_without_writing_into_it(tmp_path: Path, sources_home: Path) -> None:
    lib = _tree(tmp_path / "clib", C_LIB)
    src = prepare_source(str(lib))
    summary = index_source(src)

    assert src.name == "clib" and src.kind == "path"
    assert summary.nodes_total > 0 and summary.edges_total > 0
    assert not (lib / ".cognoia").exists()  # the folder is read, never written
    assert (sources_home / "clib" / "data" / "structure.db").is_file()
    assert [s.name for s in list_sources()] == ["clib"]

    with CognoiaDB(src.root_path, config=CognoiaConfig(use_vec=False), enable_vec=False) as db:
        branch = get_git_context(src.root_path).branch
        callers = db.find_nodes_by_name("sock_open", branch=branch)
        assert callers, "C functions of the source are in its graph"


def test_gitingest_dump_is_unpacked_into_files(tmp_path: Path) -> None:
    rule = "=" * 48
    dump = (
        "Directory structure:\n└── demo/\n\n"
        f"{rule}\nFILE: src/app.py\n{rule}\ndef start():\n    return run()\n\n\n"
        f"{rule}\nFILE: src/run.py\n{rule}\ndef run():\n    return 1\n\n\n"
        f"{rule}\nFILE: ../escape.py\n{rule}\nx = 1\n"
    )
    path = tmp_path / "demo-digest.txt"
    path.write_text(dump, encoding="utf-8")

    src = prepare_source(str(path), "demo")
    assert src.kind == "gitingest"
    tree = src.root_path
    assert (tree / "src" / "app.py").read_text(encoding="utf-8") == "def start():\n    return run()\n"
    assert not (tree.parent / "escape.py").exists()  # paths leaving the tree are dropped
    assert index_source(src).nodes_total >= 2


def test_unpack_refuses_text_that_is_not_a_dump(tmp_path: Path) -> None:
    with pytest.raises(SourceError):
        unpack_gitingest("just some text", tmp_path / "out")


def test_a_plain_large_file_becomes_a_one_file_source(tmp_path: Path) -> None:
    doc = tmp_path / "manual.md"
    doc.write_text("# Intro\n\nText.\n\n## Setup\n\nSteps.\n", encoding="utf-8")
    src = prepare_source(str(doc))
    assert src.name == "manual" and src.kind == "file"
    assert index_source(src).nodes_total >= 2


def test_names_are_checked_and_unknown_sources_list_the_known_ones(tmp_path: Path) -> None:
    assert default_name("https://github.com/redis/redis.git") == "redis"
    assert default_name("git@github.com:torvalds/linux.git") == "linux"
    with pytest.raises(SourceError):
        prepare_source(str(tmp_path), "../evil")
    prepare_source(str(_tree(tmp_path / "a", {"x.py": "def f():\n    pass\n"})))
    with pytest.raises(SourceError, match="ingested sources: a"):
        load_source("nope")


def test_vectors_by_folder_only_encode_that_folder_and_resume(tmp_path: Path) -> None:
    src = prepare_source(str(_tree(tmp_path / "clib", C_LIB)))
    save_config(src.root_path, CognoiaConfig(use_vec=False, embedding_dim=8))
    index_source(src)

    emb = CountingEmbedder()
    res = embed_source_folder(src, "net", embedder=emb, low_priority=False)
    assert res["encoded"] > 0 and res["with_vectors"] == res["symbols"]
    assert emb.encoded and not any("file_send" in t for t in emb.encoded)
    assert load_source(src.name).vec_folders == ["net"]

    emb.encoded.clear()
    again = embed_source_folder(src, "net", embedder=emb, low_priority=False)
    assert emb.encoded == [] and again["reused"] == again["symbols"]  # done work is kept

    # a later re-index (graph only) keeps the folder's vectors
    index_source(src)
    emb.encoded.clear()
    embed_source_folder(src, "net", embedder=emb, low_priority=False)
    assert emb.encoded == []


def test_mcp_tools_answer_from_a_source_and_keep_the_project_graph_apart(tmp_path: Path) -> None:
    project = _tree(tmp_path / "project", {"main.py": "def project_main():\n    return 1\n"})
    save_config(project, CognoiaConfig(use_vec=False))
    from cognoia.ast_engine.indexer import index_repository

    index_repository(project, enable_vec=False)
    src = prepare_source(str(_tree(tmp_path / "clib", C_LIB)))
    index_source(src)

    mcp = create_mcp_server(project)

    def call(tool: str, **args):  # type: ignore[no-untyped-def]
        res = asyncio.run(mcp.call_tool(tool, args))
        return json.loads(res.content[0].text)

    hits = call("query_brain", question="sock_open", source="clib")
    assert any("sock_open" in json.dumps(h) for h in hits.get("code", hits.get("hits", [])))
    own = call("query_brain", question="sock_open")
    assert "net/sock.c" not in json.dumps(own)
    detail = call("inspect_context", target="sock_bind", source="clib")
    assert "sock_open" in json.dumps(detail)  # caller found through the C call edge
    listed = call("sources", action="list")
    assert [s["name"] for s in listed["sources"]] == ["clib"]
    bad = call("query_brain", question="x", source="nope")
    assert "unknown source" in bad["error"]
    assert not (Path(open_source("clib").root) / ".cognoia").exists()


def test_status_of_a_source_without_a_job_is_done(tmp_path: Path) -> None:
    src = prepare_source(str(_tree(tmp_path / "lib", {"x.py": "def f():\n    pass\n"})))
    index_source(src)
    assert sources_action("status", name="lib")["state"] == "done"
    with pytest.raises(SourceError):
        sources_action("add")


def test_a_huge_pasted_prompt_gets_the_ingest_hint(tmp_path: Path) -> None:
    from cognoia.agents.claude_hooks import LARGE_PASTE_CHARS, handle_prompt_submit

    save_config(tmp_path, CognoiaConfig(use_vec=False))
    big = "analise este código:\n" + "int f(void) { return 0; }\n" * (LARGE_PASTE_CHARS // 20)
    res = handle_prompt_submit(tmp_path, big)
    assert res["inject"] and "sources tool" in res["text"]
    small = handle_prompt_submit(tmp_path, "onde fica o parser?")
    assert "sources tool" not in small["text"]
