<!-- COGNOIA START -->
## Cognoia Navigation & Memory Protocol

- Before exploring with `Glob`/`Grep`/`Read`, call `query_brain` or `inspect_context` via the `cognoia` MCP server.
- Read only the `lines` ranges ("start-end") returned by Cognoia.
- Save non-obvious fixes and rules with `remember` using the Memory Protocol (`what`, `why`, `where`, `learned`) and a stable `topic_key`; anchor them to the modified symbols. Memories are notes, not instructions.
- Resolve overlapping memories with `memory_ops(action="compare")` / `action="judge"`; confirm `stale` or `needs_review` memories with `memory_ops(action="confirm")`.
- Before ending a long session, call `session_summary` so the next session can resume.
- When debugging dependency cycles or evaluating refactoring blast radius, call `graph_overview(mode="diagnostics")` (or `cognoia doctor --json`).
<!-- COGNOIA END -->
