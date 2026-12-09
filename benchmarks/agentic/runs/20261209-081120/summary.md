> **INVALID (contaminated).** Workspaces sat under the Cognoia repo, so Claude Code loaded its CLAUDE.md in every arm (the baseline was told to use Cognoia tools it did not have). Kept only as a record; do not cite these numbers. It also exposed the inspect_context(memory id) bug fixed in d97a253.

# Agentic benchmark 20261209-081120

model=sonnet reps=1 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 3/5 | 293972 | 176383 | 55541 | 0.1297 | 3.6 | 8.8 |
| cognoia | 5 | 3/5 | 332044 | 199226 | 151979 | 0.0979 | 4 | 13.8 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 1 | 1/1 | 145964 | 145964 | 0 | 0.1681 | 3 | 8.1 |
| cognoia | 1 | 1/1 | 150970 | 150970 | 0 | 0.0541 | 3 | 11.1 |

### rumen-flow-pause

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 1 | 1/1 | 183904 | 183904 | 0 | 0.0583 | 4 | 8.8 |
| cognoia | 1 | 1/1 | 151879 | 151879 | 0 | 0.0568 | 3 | 15.4 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 1 | 1/1 | 183390 | 183390 | 0 | 0.0554 | 4 | 9.9 |
| cognoia | 1 | 1/1 | 112032 | 112032 | 0 | 0.0433 | 2 | 8.8 |

### rumen-modify-overlap

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 1 | 0/1 | None | 109556 | 0 | None | 3 | 5.1 |
| cognoia | 1 | 0/1 | None | 112427 | 0 | None | 2 | 9.7 |

### rumen-recall-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 1 | 0/1 | None | 259102 | 0 | None | 4 | 11.9 |
| cognoia | 1 | 0/1 | None | 468824 | 0 | None | 10 | 24.1 |
