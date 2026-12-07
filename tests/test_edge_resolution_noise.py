"""Repo-wide name matches must not turn into confident or explosive edges."""

from __future__ import annotations

from pathlib import Path

from cognoia.ast_engine.indexer import index_repository
from cognoia.storage.db import CognoiaDB


def test_bare_name_matches_stay_inferred_and_skip_tests_and_common_names(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_fs.py").write_text("def mkdir(path):\n    return path\n", encoding="utf-8")
    (tmp_path / "app.py").write_text(
        "def setup(p):\n    p.mkdir()\n    return render()\n", encoding="utf-8"
    )
    (tmp_path / "view.py").write_text("def render():\n    return 1\n", encoding="utf-8")
    for i in range(5):
        (tmp_path / f"m{i}.py").write_text("def run():\n    return 0\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Usage\n\nCall `run` or `render`.\n", encoding="utf-8")

    summary = index_repository(tmp_path, full=True, enable_vec=False)
    b = summary.branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        edges = {(e["src_id"], e["dst_id"]): (e["edge_type"], e["confidence"]) for e in db.get_all_edges(b)}

    # `p.mkdir()` in app code never resolves to a helper that a test file happens to define
    assert not any(dst.endswith("tests/test_fs.py::mkdir") for _, dst in edges)
    # a unique but unimported match is still linked, as a guess
    assert edges[(f"{b}:app.py::setup", f"{b}:view.py::render")] == ("CALLS", "INFERRED")
    # docs mentioning a name defined in many files do not fan out to all of them
    assert not any(t == "DOCUMENTS" and dst.endswith("::run") for (_, dst), (t, _) in edges.items())
    assert any(t == "DOCUMENTS" and dst == f"{b}:view.py::render" for (_, dst), (t, _) in edges.items())


def test_calls_on_objects_only_resolve_locally_or_through_imports(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "fs.py").write_text("def write_text(p, s):\n    return s\n", encoding="utf-8")
    (tmp_path / "pkg" / "util.py").write_text("def slugify(s):\n    return s\n", encoding="utf-8")
    (tmp_path / "base.py").write_text("class Base:\n    def helper(self):\n        return 1\n", encoding="utf-8")
    (tmp_path / "app.py").write_text(
        "from pkg import util\n"
        "from base import Base\n\n"
        "class App(Base):\n"
        "    def save(self, path):\n"
        "        path.write_text('x')\n"
        "        self.helper()\n"
        "        return util.slugify('a')\n",
        encoding="utf-8",
    )
    (tmp_path / "Main.java").write_text(
        "class Main {\n  void run(java.io.File f) {\n    f.write_text();\n  }\n}\n", encoding="utf-8"
    )

    b = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        calls = {(e["src_id"], e["dst_id"]) for e in db.get_all_edges(b) if e["edge_type"] == "CALLS"}

    save = f"{b}:app.py::App.save"
    # `path.write_text()` is a method of whatever `path` is, not the repo's lone write_text
    assert (save, f"{b}:pkg/fs.py::write_text") not in calls
    assert (f"{b}:Main.java::Main.run", f"{b}:pkg/fs.py::write_text") not in calls
    # self.* keeps the repo-wide fallback (inherited methods); module.* resolves via imports
    assert (save, f"{b}:base.py::Base.helper") in calls
    assert (save, f"{b}:pkg/util.py::slugify") in calls


def test_bare_calls_never_reach_methods_except_implicit_this(tmp_path: Path) -> None:
    (tmp_path / "console.py").write_text(
        "class ChatConsole:\n    def print(self, s):\n        return s\n\n"
        "def show(s):\n    print(s)\n    return render(s)\n\n"
        "def render(s):\n    return s\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("import console\n\ndef run():\n    print('hi')\n", encoding="utf-8")
    (tmp_path / "Shape.java").write_text(
        "class Shape {\n  int area() { return 1; }\n  int twice() { return area() * 2; }\n}\n", encoding="utf-8"
    )

    b = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        calls = {(e["src_id"], e["dst_id"]) for e in db.get_all_edges(b) if e["edge_type"] == "CALLS"}

    method = f"{b}:console.py::ChatConsole.print"
    assert (f"{b}:app.py::run", method) not in calls  # builtin print, imported module
    assert (f"{b}:console.py::show", method) not in calls  # builtin print, same file
    assert (f"{b}:console.py::show", f"{b}:console.py::render") in calls
    assert (f"{b}:Shape.java::Shape.twice", f"{b}:Shape.java::Shape.area") in calls  # implicit this


def test_object_calls_to_imported_methods_are_guesses_and_skip_builtin_names(tmp_path: Path) -> None:
    (tmp_path / "registry.py").write_text(
        "class Registry:\n"
        "    def get(self, k):\n        return k\n"
        "    def resolve_alias(self, k):\n        return k\n\n"
        "def build():\n    return Registry()\n",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        "import registry\n\n"
        "def run(cfg):\n"
        "    reg = registry.build()\n"
        "    cfg.get('x')\n"
        "    return reg.resolve_alias('y')\n",
        encoding="utf-8",
    )

    b = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        calls = {
            (e["src_id"], e["dst_id"]): e["confidence"]
            for e in db.get_all_edges(b)
            if e["edge_type"] == "CALLS"
        }

    run = f"{b}:app.py::run"
    assert (run, f"{b}:registry.py::Registry.get") not in calls  # cfg.get is dict.get
    assert calls[(run, f"{b}:registry.py::Registry.resolve_alias")] == "INFERRED"
    assert calls[(run, f"{b}:registry.py::build")] == "EXTRACTED"  # module.function()


def test_bare_builtin_calls_do_not_guess_a_project_function(tmp_path: Path) -> None:
    (tmp_path / "live.py").write_text("def open(url):\n    return url\n", encoding="utf-8")
    (tmp_path / "files.py").write_text("def load(p):\n    with open(p) as fh:\n        return fh.read()\n", encoding="utf-8")
    (tmp_path / "conn.py").write_text("from live import open\n\ndef connect(u):\n    return open(u)\n", encoding="utf-8")

    b = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        calls = {(e["src_id"], e["dst_id"]) for e in db.get_all_edges(b) if e["edge_type"] == "CALLS"}

    assert (f"{b}:files.py::load", f"{b}:live.py::open") not in calls  # builtin open
    assert (f"{b}:conn.py::connect", f"{b}:live.py::open") in calls  # imported on purpose
