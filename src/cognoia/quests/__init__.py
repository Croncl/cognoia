"""Questboard: missions shared by the agents of a repository (ADR-073, ADR-074, ADR-082).

The package holds the three parts of the board, one module each:

- `board`: the rules and the store (`QuestBoard`, `quest_action` for the MCP tool, who may
  take what, leases, attempts). Everything else goes through it.
- `cli`: `cognoia quest ...`, the board from the terminal (`quest_app`).
- `runner`: `cognoia quest run`, the headless runner that hands quests to a local agent CLI
  in a worktree of its own.

Import from the module that defines a name (`from cognoia.quests.board import QuestBoard`);
this file re-exports nothing, so importing the board never loads the runner or Typer.
"""
