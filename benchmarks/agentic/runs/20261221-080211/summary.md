# Agentic benchmark 20261221-080211

model=sonnet reps=3 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 6 | 6/6 | 121563 | 121563 | 19684 | 0.0618 | 2.3 | 7.6 |
| cognoia | 6 | 6/6 | 146433 | 146433 | 37836 | 0.0703 | 2.8 | 10.2 |

### smoke-locate-bom

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 3 | 3/3 | 108842 | 108842 | 348 | 0.0769 | 2 | 5.2 |
| cognoia | 3 | 3/3 | 114372 | 114372 | 24 | 0.0848 | 2 | 7.9 |

### smoke-flow-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 3 | 3/3 | 134284 | 134284 | 21977 | 0.0467 | 2.7 | 10.0 |
| cognoia | 3 | 3/3 | 178494 | 178494 | 22254 | 0.0557 | 3.7 | 12.4 |
