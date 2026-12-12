# Agentic benchmark 20261212-104555

model=None reps=5 bare=False arms=cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 10 | 10/10 | 95428 | 95428 | 18370 | 0.0953 | 1.5 | 10.3 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 112852 | 112852 | 40 | 0.0888 | 2 | 9.8 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 78003 | 78003 | 499 | 0.1018 | 1 | 10.8 |
