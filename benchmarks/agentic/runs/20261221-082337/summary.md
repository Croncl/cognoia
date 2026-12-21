# Agentic benchmark 20261221-082337

model=sonnet reps=3 bare=False arms=cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 3 | 3/3 | 75649 | 75649 | 22 | 0.038 | 1 | 7.0 |

### smoke-flow-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 3 | 3/3 | 75649 | 75649 | 22 | 0.038 | 1 | 7.0 |
