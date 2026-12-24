"""Cognoia CLI entry point: `cognoia = "cognoia.cli:app"` in pyproject.toml (ADR-082).

One module per area of the command line, each registering its commands on the shared `app`:

- `_common`: `app`, `console`, `RepoPathOption`, `SourceOption`, `resolve_root`.
- `project`: `init`, `index`, `stats`, `doctor`, `hooks git install|uninstall`, `uninstall`.
- `upgrade`: `upgrade` (the command and every project on this machine).
- `sources`: `ingest`, `sources list|update|vec|remove`.
- `explore`: `query`, `digest`, `view`, `diagram`, `impact`, `check`, `tour`.
- `memory`: `remember`, `stale`, `memory ...`, `sync export|import`.
- `agents`: `setup`, `mcp`, `hook`.
- `evaluation`: `eval run|add|generate`.
- `cognoia.quests.cli`: `quest ...` (lives with the questboard).

The order of the imports below is the order of the commands in `cognoia --help`. Only `app` is
exported; anything else is imported from the module that defines it.
"""

from __future__ import annotations

from cognoia.cli._common import app

# Import order = order of `cognoia --help` (setup and daily use first), so isort is off here.
# isort: off
from cognoia.cli import project, upgrade, sources, explore, memory, agents, evaluation  # noqa: F401 - registers commands
# isort: on

from cognoia.quests.cli import quest_app

app.add_typer(memory.sync_app, name="sync")
app.add_typer(memory.memory_app, name="memory")
app.add_typer(evaluation.eval_app, name="eval")
app.add_typer(project.hooks_app, name="hooks")
app.add_typer(quest_app, name="quest")
app.add_typer(sources.sources_app, name="sources")

__all__ = ["app"]
