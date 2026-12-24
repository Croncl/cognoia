"""Tests for the module-level architecture map (viewer's Arquitetura tab)."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.architecture import build_architecture, module_summary
from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(root: Path) -> str:
    # app/cli.py -> core/service.py -> core/store.py -> app/config.py; lib/a.py <-> lib/b.py
    _write(root, "app/__init__.py", "")
    _write(
        root,
        "app/cli.py",
        '"""Command line entry. Parses arguments."""\nfrom core.service import run_service\n\n'
        "def main():\n    return run_service()\n",
    )
    _write(root, "app/config.py", "def load_settings():\n    return {}\n")
    _write(root, "core/__init__.py", '"""Core services of the app."""\n')
    _write(
        root,
        "core/service.py",
        "from core.store import save_item\n\ndef run_service():\n    return save_item()\n",
    )
    _write(
        root,
        "core/store.py",
        "from app.config import load_settings\n\ndef save_item():\n    return load_settings()\n",
    )
    _write(root, "lib/a.py", "from lib.b import step_b\n\ndef step_a():\n    return step_b()\n")
    _write(root, "lib/b.py", "from lib.a import step_a\n\ndef step_b():\n    step_a()\n    return step_a()\n")
    _write(root, "tests/test_core.py", "from core.service import run_service\n\ndef test_run():\n    run_service()\n")
    return index_repository(root, full=True, enable_vec=False).branch


def _edge(arch: dict, src: str, dst: str) -> dict | None:
    return next((e for e in arch["edges"] if e["src"] == src and e["dst"] == dst), None)


def test_architecture_layers_cycles_and_tests(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path)
        with_tests = build_architecture(db, branch, tmp_path, include_tests=True)

    modules = {m["id"]: m for m in arch["modules"]}
    assert arch["level"] == "file"
    assert "app/__init__.py" not in modules  # no symbols: no box
    assert "tests/test_core.py" not in modules
    assert "tests/test_core.py" in {m["id"] for m in with_tests["modules"]}

    call = _edge(arch, "app/cli.py", "core/service.py")
    assert call is not None and call["class"] == "code" and "run_service" in call["top"]
    assert not call["cycle"] and not call["upward"]

    # The cycle is flagged on both sides; exactly one side is the suggested cut, and the
    # heavier direction (b calls a twice) is kept as the flow.
    ab, ba = _edge(arch, "lib/a.py", "lib/b.py"), _edge(arch, "lib/b.py", "lib/a.py")
    assert ab and ba and ab["cycle"] and ba["cycle"]
    assert ab["upward"] != ba["upward"]
    assert arch["totals"]["cycle_edges"] == 2 and arch["totals"]["upward_edges"] == 1

    # cli.py is an entry point and sits above core; config.py, a leaf of the same folder used
    # from core, is split into a lower part of app/ instead of dragging cli.py down with it.
    assert modules["app/cli.py"]["entry"]
    groups = {g["id"]: g for g in arch["groups"]}
    cli_group = groups[modules["app/cli.py"]["group"]]
    config_group = groups[modules["app/config.py"]["group"]]
    core_group = groups[modules["core/service.py"]["group"]]
    assert cli_group["rank"] < core_group["rank"] < config_group["rank"]
    assert cli_group["path"] == config_group["path"] == "app"
    assert (cli_group["part"], config_group["part"]) == (1, 2)

    assert modules["app/cli.py"]["summary"] == "Command line entry"
    assert core_group["summary"] == "Core services of the app"


def test_architecture_falls_back_to_folders(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path, max_modules=3)

    assert arch["level"] == "folder"
    ids = {m["id"] for m in arch["modules"]}
    assert ids <= {"app", "core", "lib"}
    assert _edge(arch, "app", "core") is not None
    assert all(m["kind"] == "folder" for m in arch["modules"])


def test_module_summary_reads_docstring_or_comment(tmp_path: Path) -> None:
    py = tmp_path / "m.py"
    py.write_text('#!/usr/bin/env python\n"""Loads the index. More text here."""\n', encoding="utf-8")
    js = tmp_path / "m.js"
    js.write_text("// Renders the graph view.\n// second line\nconst x = 1;\n", encoding="utf-8")
    empty = tmp_path / "e.py"
    empty.write_text("x = 1\n", encoding="utf-8")
    assert module_summary(py) == "Loads the index"
    assert module_summary(js) == "Renders the graph view"
    assert module_summary(empty) is None


def test_architecture_endpoint_and_export(tmp_path: Path) -> None:
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen

    from cognoia.viewer.server import export_graph_file, make_viewer_handler

    _project(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_viewer_handler(tmp_path))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/architecture") as resp:
            plain = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/api/architecture?tests=1") as resp:
            tests = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
    assert not plain["include_tests"] and tests["include_tests"]
    assert len(tests["modules"]) == len(plain["modules"]) + 1
    assert 'data-tab="arch"' in page and "const EMBEDDED_ARCH = /*__ARCH__*/null" in page
    assert 'id="btn-theme"' in page and "cognoia-theme" in page  # soft light/dark theme switch

    out = export_graph_file(tmp_path, tmp_path / "out" / "graph.html")
    html = out.read_text(encoding="utf-8")
    assert "/*__ARCH__*/null" not in html and '"include_tests": true' in html


def test_architecture_diagnostics_layers_and_instability(tmp_path: Path) -> None:
    branch = _project(tmp_path)
    # Declared top-down: app, then core. core/store.py -> app/config.py goes upward.
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path, layers=[["app/"], ["core/"]])
        plain = build_architecture(db, branch, tmp_path, layers=[])

    modules = {m["id"]: m for m in arch["modules"]}
    assert modules["app/cli.py"]["layer"] == 0 and modules["core/store.py"]["layer"] == 1
    assert modules["lib/a.py"]["layer"] is None
    # cli.py only uses (I=1), config.py is only used (I=0).
    assert modules["app/cli.py"]["instability"] == 1.0
    assert modules["app/config.py"]["instability"] == 0.0

    diag = arch["diagnostics"]
    assert [(v["src"], v["dst"], v["src_layer"], v["dst_layer"]) for v in diag["layer_violations"]] == [
        ("core/store.py", "app/config.py", 1, 0)
    ]
    assert _edge(arch, "core/store.py", "app/config.py")["layer_violation"]
    assert not _edge(arch, "app/cli.py", "core/service.py")["layer_violation"]
    assert set(diag["unlayered"]) == {"lib/a.py", "lib/b.py"}
    [cycle] = diag["cycles"]
    assert cycle["modules"] == ["lib/a.py", "lib/b.py"] and len(cycle["cut"]) == 1
    assert {"unstable_dependencies", "large_modules", "most_used", "most_dependent"} <= set(diag)

    # Without layers nothing is a violation and nothing is "unlayered".
    assert plain["diagnostics"]["layer_violations"] == [] and plain["diagnostics"]["unlayered"] == []
    assert all(m["layer"] is None for m in plain["modules"])


def test_layers_from_config(tmp_path: Path) -> None:
    from cognoia.config import _parse_layers, load_config

    assert _parse_layers([["a/", "b.py"], "c/ d/", 3, []]) == [["a/", "b.py"], ["c/", "d/"]]
    assert _parse_layers("nope") == []
    branch = _project(tmp_path)
    _write(tmp_path, ".cognoia/config.toml", 'layers = ["app/", "core/"]\n')
    assert load_config(tmp_path).layers == [["app/"], ["core/"]]
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path)
    assert arch["layers"] == [["app/"], ["core/"]]
    assert len(arch["diagnostics"]["layer_violations"]) == 1


def test_summary_mermaid_cli_and_mcp(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from cognoia.agents.tool_service import CognoiaToolService
    from cognoia.ast_engine.architecture import architecture_summary
    from cognoia.ast_engine.diagram import per_file
    from cognoia.cli import app

    branch = _project(tmp_path)
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path)

    summary = architecture_summary(arch)
    assert summary["entry_points"] == ["app/cli.py"]
    assert summary["folder_links"] == ["app -> core (2)", "core -> app (part 2) (2)"]
    assert "app" in summary["layers_top_down"][0] and "core" not in summary["layers_top_down"][0]
    assert any(m.startswith("cli.py (") for m in summary["folders"]["app"])

    per_file_map = per_file(arch)
    assert per_file_map.startswith("flowchart TD\n") and per_file_map.count("subgraph ") == len(arch["groups"])
    assert '["cli.py"]' in per_file_map
    drawn = per_file_map.count("-->|") + per_file_map.count("-.->|")
    assert drawn == sum(1 for e in arch["edges"] if e["class"] != "inferred")
    assert "linkStyle" in per_file_map  # the lib/a <-> lib/b cycle is red

    runner = CliRunner()
    text = runner.invoke(app, ["diagram", "--path", str(tmp_path)])
    assert text.exit_code == 0, text.output
    assert "Layers (top uses bottom):" in text.output and "cycle: lib/a.py <-> lib/b.py" in text.output
    merm = runner.invoke(app, ["diagram", "--mermaid", "--path", str(tmp_path)])
    assert merm.output.startswith("flowchart TD")
    out = tmp_path / "arch.md"
    assert runner.invoke(app, ["diagram", "-o", str(out), "--path", str(tmp_path)]).exit_code == 0
    md = out.read_text(encoding="utf-8")
    assert "```mermaid\nflowchart TD" in md and "**How to read it**" in md and "| What it is for |" in md
    files = runner.invoke(app, ["diagram", "--mermaid", "--files", "--path", str(tmp_path)])
    assert files.output == per_file_map
    js = runner.invoke(app, ["diagram", "--json", "--tests", "--path", str(tmp_path)])
    assert '"include_tests": true' in js.output

    svc = CognoiaToolService(tmp_path)
    for mode in ("architecture", "module"):
        res = svc.graph_overview(mode=mode)
        assert res["mode"] == "architecture" and res["entry_points"] == ["app/cli.py"]


def test_unstable_dependency_ignores_private_parts() -> None:
    from collections import Counter

    from cognoia.ast_engine.architecture import _diagnostics

    # hub.py is stable (5 users, uses 2 modules); part.py is used only by hub.py (a mixin),
    # shared.py by hub.py and x.py. Both are unstable; only shared.py is worth reporting.
    edges = {("u1", "hub"): 1, ("u2", "hub"): 1, ("u3", "hub"): 1, ("u4", "hub"): 1, ("u5", "hub"): 1,
             ("hub", "part"): 1, ("hub", "shared"): 1,
             ("x", "shared"): 1, ("part", "y1"): 1, ("part", "y2"): 1, ("part", "y3"): 1,
             ("shared", "y1"): 1, ("shared", "y2"): 1, ("shared", "y3"): 1, ("shared", "y4"): 1, ("shared", "y5"): 1}
    mods = sorted({m for e in edges for m in e})
    fin, fout = Counter(b for _, b in edges), Counter(a for a, _ in edges)
    inst = {m: round(fout[m] / (fin[m] + fout[m]), 2) for m in mods}
    diag = _diagnostics(mods, edges, dict.fromkeys(edges, "code"), set(), set(), set(), {}, Counter(), fin, fout, inst)
    assert inst["hub"] <= 0.3 and inst["part"] >= 0.7 and inst["shared"] >= 0.7
    assert [(d["src"], d["dst"]) for d in diag["unstable_dependencies"]] == [("hub", "shared")]


def _arch(root: Path) -> dict:
    branch = index_repository(root, full=True, enable_vec=False).branch
    with CognoiaDB(root, enable_vec=False) as db:
        return build_architecture(db, branch, root)


def test_overview_keeps_the_arrows_that_tell_the_structure(tmp_path: Path) -> None:
    from cognoia.ast_engine.diagram import build_overview, overview, overview_document

    # cli -> services -> storage, and cli -> storage once: implied by the longer way.
    # storage -> cli closes a cycle. alone/ links to nothing.
    _write(tmp_path, "storage/db.py", '"""Where rows live (ADR-001)."""\n\ndef save_row():\n    return 1\n')
    _write(tmp_path, "storage/hook.py", "from cli.main import refresh\n\ndef notify():\n    refresh()\n")
    _write(
        tmp_path,
        "services/orders.py",
        "from storage.db import save_row\n\ndef place():\n    return save_row()\n\ndef again():\n    return save_row()\n",
    )
    _write(
        tmp_path,
        "cli/main.py",
        "from services.orders import again, place\nfrom storage.db import save_row\n\n"
        "def refresh():\n    place()\n    again()\n\ndef run():\n    place()\n    again()\n    save_row()\n",
    )
    _write(tmp_path, "alone/tool.py", "def lonely():\n    return 0\n")
    arch = _arch(tmp_path)

    view = build_overview(arch)
    assert view.unit == "folder"
    assert {(a, b) for a, b, _ in view.arrows} == {("cli", "services"), ("services", "storage")}
    assert view.hidden == 1
    assert [(a, b) for a, b, _ in view.against] == [("storage", "cli")]
    assert [b.path for b in view.isolated] == ["alone"]

    text = overview(arch, link_base="https://github.com/me/app/tree/main")
    assert text.count(" -->") == 2 and text.count("-.-|") == 1 and "stroke:#dc2626" in text
    assert "No links found:" in text and "alone" in text
    assert 'click b0 "https://github.com/me/app/tree/main/cli"' in text
    assert '[("' in text  # storage/ is drawn as a database
    # storage -> cli is written downwards, so that Mermaid keeps cli on top.
    assert 'b0 -.-|"↑ 2"| b2' in text and "<b>cli</b>" in text.split("b0[", 1)[1].splitlines()[0]
    page = overview_document(arch)
    assert "1 direct link is not drawn" in page and "Dashed red" in page and "click " not in page
    assert "| `alone` |" in page


def test_overview_keeps_the_main_link_of_a_box(tmp_path: Path) -> None:
    from cognoia.ast_engine.diagram import build_overview

    # cli uses storage far more than services: that arrow stays although services leads there.
    _write(tmp_path, "storage/db.py", "def save_row():\n    return 1\n")
    _write(tmp_path, "services/orders.py", "from storage.db import save_row\n\ndef place():\n    return save_row()\n")
    calls = "".join(f"def cmd_{i}():\n    return save_row()\n\n" for i in range(6))
    imports = "from services.orders import place\nfrom storage.db import save_row\n\n"
    _write(tmp_path, "cli/main.py", imports + calls + "def run():\n    return place()\n")
    view = build_overview(_arch(tmp_path))
    assert ("cli", "storage") in {(a, b) for a, b, _ in view.arrows} and view.hidden == 0


def test_overview_draws_files_when_there_are_few_folders(tmp_path: Path) -> None:
    from cognoia.ast_engine.diagram import build_overview, overview

    _write(tmp_path, "pkg/a.py", '"""Says "hi" to <all>."""\nfrom pkg.b import two\n\ndef one():\n    return two()\n')
    _write(tmp_path, "pkg/b.py", "def two():\n    return 2\n")
    arch = _arch(tmp_path)
    view = build_overview(arch)
    assert view.unit == "file" and [(a, b) for a, b, _ in view.arrows] == [("pkg/a.py", "pkg/b.py")]
    assert "Says #quot;hi#quot; to &lt;all&gt;" in overview(arch)


def test_github_base_reads_the_origin_remote(tmp_path: Path) -> None:
    import pygit2

    from cognoia.ast_engine.diagram import github_base

    assert github_base(tmp_path, "main") is None
    repo = pygit2.init_repository(str(tmp_path))
    assert github_base(tmp_path, "main") is None
    repo.remotes.create("origin", "git@github.com:me/my.app.git")
    assert github_base(tmp_path, "feat/x") == "https://github.com/me/my.app/tree/feat/x"
    (tmp_path / "sub").mkdir()
    assert github_base(tmp_path / "sub", "main") is None
    repo.remotes.set_url("origin", "https://gitlab.com/me/app.git")
    assert github_base(tmp_path, "main") is None


def test_layers_give_back_the_cuts_that_close_no_cycle() -> None:
    from cognoia.ast_engine.architecture import _layers

    # Cutting the light cli -> db did not open the cycle; cutting db -> cli did.
    edges = {("cli", "svc"): 6, ("svc", "db"): 3, ("cli", "db"): 1, ("db", "cli"): 2}
    ranks, upward = _layers(["cli", "db", "svc"], edges)
    assert upward == {("db", "cli")}
    assert ranks == {"cli": 0, "svc": 1, "db": 2}
