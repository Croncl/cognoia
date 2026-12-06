"""Tests for Jupyter `.ipynb` extraction (`notebook_cell`, `DOCUMENTS`, `CELL_USES`)."""

from __future__ import annotations

import json
from pathlib import Path

from syngraph.ast_engine.indexer import index_repository
from syngraph.storage.db import SynGraphDB


def test_notebook_extraction_cells_and_edges(tmp_path: Path) -> None:
    nb_content = {
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": ["# Data Loader\n", "Loads and cleans input records.\n"],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "source": [
                    "%matplotlib inline\n",
                    "def load_rows():\n",
                    "    return [1, 2, 3]\n",
                ],
                "outputs": [],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "source": [
                    "rows = load_rows()\n",
                    "total = sum(rows)\n",
                ],
                "outputs": [],
            },
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    nb_path = tmp_path / "analysis.ipynb"
    nb_path.write_text(json.dumps(nb_content), encoding="utf-8")

    summary = index_repository(tmp_path, full=True, enable_vec=False)
    assert summary.files_indexed == 1

    with SynGraphDB(tmp_path, enable_vec=False) as db:
        nodes = db.get_all_nodes(summary.branch)
        kinds = {n["id"]: n["kind"] for n in nodes}
        assert kinds[f"{summary.branch}:analysis.ipynb::cell_000"] == "doc_section"
        assert kinds[f"{summary.branch}:analysis.ipynb::cell_001"] == "notebook_cell"
        assert kinds[f"{summary.branch}:analysis.ipynb::cell_002"] == "notebook_cell"
        assert kinds[f"{summary.branch}:analysis.ipynb::cell_001.load_rows"] == "function"

        edges = db.get_all_edges(summary.branch)
        edge_tuples = {(e["src_id"], e["dst_id"], e["edge_type"]) for e in edges}
        assert (
            f"{summary.branch}:analysis.ipynb::cell_000",
            f"{summary.branch}:analysis.ipynb::cell_001",
            "DOCUMENTS",
        ) in edge_tuples
        assert (
            f"{summary.branch}:analysis.ipynb::cell_002",
            f"{summary.branch}:analysis.ipynb::cell_001",
            "CELL_USES",
        ) in edge_tuples
