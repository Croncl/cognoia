# Agentic benchmark 20261212-100309

model=sonnet reps=5 bare=False arms=cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 20 | 20/20 | 117170 | 117170 | 31483 | 0.0513 | 2.1 | 12.6 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 113135 | 113135 | 96 | 0.0468 | 2 | 11.7 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 97098 | 97098 | 20867 | 0.0393 | 1.6 | 10.1 |

### rumen-modify-overlap

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 158912 | 158912 | 27406 | 0.0683 | 3 | 17.4 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cognoia | 5 | 5/5 | 99533 | 99533 | 20755 | 0.0506 | 1.8 | 11.2 |
