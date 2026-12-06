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
