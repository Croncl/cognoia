"""Automatic layer roles by path rules (ADR-060)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognoia.ast_engine.architecture import architecture_summary, build_architecture
from cognoia.ast_engine.graph_ops import is_test_path
from cognoia.ast_engine.indexer import index_repository
from cognoia.ast_engine.roles import path_role
from cognoia.storage.db import CognoiaDB


@pytest.mark.parametrize(
    ("path", "role"),
    [
        ("src/app/cli.py", "cli"),
        ("src/app/__main__.py", "cli"),
        ("cmd/server/run.go", "cli"),
        ("src/main.rs", "cli"),
        ("api/routes/users.ts", "api"),
        ("src/viewer/server.py", "api"),
        ("app/controllers/UserController.php", "api"),
        ("src/components/Button.tsx", "ui"),
        ("web/src/App.vue", "ui"),
        ("src/hooks/useCart.ts", "ui"),
        ("src/git/hooks.py", "core"),  # a Python hooks module is no UI
        ("src/blog/views.py", "core"),
        ("src/storage/db.py", "data"),
        ("migrations/0001_init.sql", "data"),
        ("app/models/user.rb", "data"),
        ("src/utils/strings.ts", "util"),
        ("util/coding.h", "util"),
        ("src/config.py", "config"),
        ("src/engine/scheduler.rs", "core"),
        ("tests/test_db.py", "test"),
        ("packages/x/__tests__/a.spec.ts", "test"),
        ("src/foo.test.tsx", "test"),
    ],
)
def test_path_role(path: str, role: str) -> None:
    assert path_role(path) == role


def test_folder_roles() -> None:
    assert path_role("src/components", is_folder=True) == "ui"
    assert path_role("packages/core/__tests__", is_folder=True) == "test"
    assert path_role("lib", is_folder=True) == "core"


def test_js_and_spec_tests_are_test_paths() -> None:
    assert is_test_path("packages/a/__tests__/x.ts")
    assert is_test_path("src/a.spec.ts") and is_test_path("src/a.test.js") and is_test_path("spec/a_spec.rb")
    assert not is_test_path("src/inspector.ts") and not is_test_path("src/latest.py")


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_architecture_carries_roles(tmp_path: Path) -> None:
    _write(tmp_path, "app/cli.py", "from app.storage import save\n\ndef main():\n    save()\n")
    _write(tmp_path, "app/storage.py", "from app.helpers import clean\n\ndef save():\n    clean()\n")
    _write(tmp_path, "app/helpers.py", "def clean():\n    return 1\n")
    branch = index_repository(tmp_path, full=True, enable_vec=False).branch
    with CognoiaDB(tmp_path, enable_vec=False) as db:
        arch = build_architecture(db, branch, tmp_path)
    roles = {m["path"]: m["role"] for m in arch["modules"]}
    assert roles == {"app/cli.py": "cli", "app/storage.py": "data", "app/helpers.py": "util"}
    assert list(arch["roles"]) == ["cli", "data", "util"]  # display order, top-down
    assert arch["roles"]["data"] == "dados"
    assert arch["groups"][0]["role"] in {"cli", "data", "util"}
    assert architecture_summary(arch)["roles"]["cli"] == ["app/cli.py"]
