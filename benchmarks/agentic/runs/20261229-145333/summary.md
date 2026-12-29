# Agentic benchmark 20261229-145333

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=notes, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 488210 | 488210 | 117003 | 0.2369 | 9.2 | 55.1 |
| cognoia | 10 | 10/10 | 381088 | 381088 | 133177 | 0.1668 | 10.3 | 54.2 |

### memory-previdia-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 488210 | 488210 | 117003 | 0.2369 | 9.2 | 55.1 |
| cognoia | 10 | 10/10 | 381088 | 381088 | 133177 | 0.1668 | 10.3 | 54.2 |
