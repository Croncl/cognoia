"""Automatic layer role of a file or folder, by rules on its path (ADR-060).

No LLM and no configuration: the name of the file, then its folders from the deepest up, then
its extension decide the role. Roles describe a module (a badge in the Arquitetura tab, a group in
the agent summary); they are not used to flag links as going the wrong way, because measured on
real projects most such links were normal (components used by actions in a frontend, public
headers in `include/` used by everything in C). Layers that are rules live in `.cognoia/config.toml`.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from cognoia.ast_engine.graph_ops import is_test_path

# Display order, roughly top-down: entry points and screens, then logic, data and helpers.
ROLE_ORDER = ("ui", "cli", "api", "core", "data", "util", "config", "test")
ROLE_LABEL = {
    "ui": "interface",
    "cli": "linha de comando",
    "api": "API / rotas",
    "core": "núcleo",
    "data": "dados",
    "util": "utilitário",
    "config": "configuração",
    "test": "teste",
}

_FILE_TOKENS: dict[str, frozenset[str]] = {
    "cli": frozenset(
        {"cli", "main", "cmd", "command", "commands", "argparse", "console", "repl", "bin"}
    ),
    "api": frozenset(
        {
            "api",
            "route",
            "routes",
            "router",
            "routers",
            "controller",
            "controllers",
            "handler",
            "handlers",
            "endpoint",
            "endpoints",
            "server",
            "rest",
            "graphql",
            "rpc",
            "grpc",
            "mcp",
            "middleware",
            "webhook",
            "webhooks",
            "resolver",
            "resolvers",
        }
    ),
    "ui": frozenset(
        {
            "component",
            "components",
            "page",
            "pages",
            "widget",
            "widgets",
            "screen",
            "screens",
            "ui",
            "dialog",
            "modal",
            "toolbar",
            "sidebar",
            "menu",
            "button",
        }
    ),
    "data": frozenset(
        {
            "db",
            "database",
            "model",
            "models",
            "schema",
            "schemas",
            "store",
            "stores",
            "storage",
            "repository",
            "repositories",
            "repo",
            "dao",
            "entity",
            "entities",
            "migration",
            "migrations",
            "orm",
            "sql",
            "query",
            "queries",
            "persistence",
            "cache",
            "table",
            "tables",
            "record",
            "records",
        }
    ),
    "util": frozenset(
        {
            "util",
            "utils",
            "utility",
            "utilities",
            "helper",
            "helpers",
            "common",
            "shared",
            "misc",
            "tools",
            "toolkit",
            "support",
            "extensions",
            "ext",
        }
    ),
    "config": frozenset(
        {
            "config",
            "configs",
            "configuration",
            "settings",
            "conf",
            "constants",
            "consts",
            "defaults",
            "options",
        }
    ),
}
# Words that mean UI only in frontend code: a Python `views.py` holds request handlers, a
# `hooks.py` holds git or agent hooks.
_UI_WEAK = frozenset(
    {
        "view",
        "views",
        "hook",
        "hooks",
        "layout",
        "layouts",
        "template",
        "templates",
        "style",
        "styles",
        "theme",
    }
)
# Folder names say the role more loosely than file names: `lib/` and `core/` are the main code,
# a `server/` folder holds services as much as routes.
_DIR_TOKENS: dict[str, frozenset[str]] = {
    **_FILE_TOKENS,
    "cli": frozenset({"cli", "cmd", "bin", "commands", "scripts"}),
    "api": _FILE_TOKENS["api"] - {"server", "hook", "hooks"},
    "ui": _FILE_TOKENS["ui"]
    | _UI_WEAK
    | {"frontend", "static", "public", "assets", "client", "web", "www", "gui", "app_ui"},
    "core": frozenset(
        {"core", "domain", "services", "service", "usecases", "business", "logic", "engine"}
    ),
}
_ORDER = ("config", "cli", "api", "ui", "data", "util", "core")
_UI_EXTS = frozenset(
    {
        ".tsx",
        ".jsx",
        ".vue",
        ".svelte",
        ".astro",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".sass",
        ".less",
    }
)
_JS_EXTS = frozenset({".js", ".ts", ".mjs", ".cjs"})
_DATA_EXTS = frozenset({".sql", ".prisma", ".graphql", ".gql"})
_MAIN_STEMS = frozenset({"__main__", "main"})
_SPLIT = re.compile(r"[^a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _tokens(name: str) -> set[str]:
    return {t for t in _SPLIT.split(_CAMEL.sub("_", name).lower()) if t}


def _match(tokens: set[str], table: dict[str, frozenset[str]]) -> str | None:
    for role in _ORDER:
        if tokens & table.get(role, frozenset()):
            return role
    return None


def path_role(path: str, *, is_folder: bool = False) -> str:
    """Role of `path`: ui, cli, api, core, data, util, config or test."""
    if is_test_path(path) or (
        is_folder and _tokens(PurePosixPath(path).name) & {"test", "tests", "spec", "specs"}
    ):
        return "test"
    p = PurePosixPath(path)
    if not is_folder:
        if p.stem in _MAIN_STEMS:
            return "cli"
        tokens = _tokens(p.stem)
        if role := _match(tokens, _FILE_TOKENS):
            return role
        if p.suffix.lower() in _UI_EXTS | _JS_EXTS and tokens & _UI_WEAK:
            return "ui"
    folders = p.parts if is_folder else p.parts[:-1]
    for folder in reversed(folders):
        if role := _match(_tokens(folder), _DIR_TOKENS):
            return role
    if not is_folder:
        if p.suffix.lower() in _UI_EXTS:
            return "ui"
        if p.suffix.lower() in _DATA_EXTS:
            return "data"
    return "core"
