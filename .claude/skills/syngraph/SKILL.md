---
name: syngraph
description: Use SynGraph structural code graph and versioned episodic memory before exploring files or making architectural changes.
---

# SynGraph Rules

1. **Before exploring with `Glob`/`Grep`/`Read`**: call `query_brain` or `inspect_context` to locate files, symbol line ranges, and historical rules already known.
2. **Read only the necessary slice**: use `start_line`/`end_line` returned by the graph instead of loading whole files.
3. **Do not load history by default**: only call `memory_ops(action="history")` when investigating how a decision evolved.
4. **Close the loop**: after fixing a non-obvious bug, discovering a gotcha, or receiving a business rule, call `remember` anchored to the affected symbol IDs.
5. **Handle staleness**: if `inspect_context` warns about a `stale` or `needs_review` memory, inspect the current code and call `memory_ops(action="confirm")` or `action="supersede"`.
6. **Diagnose architecture & dependencies**: when debugging circular imports, assessing refactoring blast radius, or auditing coupling, call `graph_overview(mode="diagnostics")` (or `syngraph doctor --json`) to inspect cycles, chokepoints (`betweenness`), `in_degree`/`out_degree`, cross-community leaks, and `risk_hotspots`.
