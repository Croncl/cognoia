---
description: Answer using the Cognoia code graph (cheaper than grep/sed exploration)
argument-hint: <question about the code>
model: sonnet
effort: low
---
<!-- cognoia-command: cg -->
Answer this question about the code using the Cognoia graph: $ARGUMENTS

1. Call `mcp__cognoia__query_brain(question, limit=4)`.
2. `mcp__cognoia__inspect_context` only for the 1-2 symbols that answer the question; read at most 3 of the line ranges returned. No grep/sed unless the graph returns nothing.
3. Answer briefly, citing file:line.
