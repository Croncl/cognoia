# Agentic benchmark 20261212-103009

model=None reps=5 bare=False arms=cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 10 | 10/10 | 95022 | 95022 | 18197 | 0.1181 | 1.5 | 10.0 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 112283 | 112283 | 31 | 0.1351 | 2 | 9.9 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 77761 | 77761 | 444 | 0.1011 | 1 | 10.2 |
