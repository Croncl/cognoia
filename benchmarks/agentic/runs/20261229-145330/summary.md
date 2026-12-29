# Agentic benchmark 20261229-145330

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=notes, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 451471 | 451471 | 90910 | 0.2776 | 8.2 | 35.1 |
| cognoia | 10 | 10/10 | 260882 | 260882 | 34766 | 0.1615 | 7.4 | 47.2 |

### memory-rumen-dpi

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 451471 | 451471 | 90910 | 0.2776 | 8.2 | 35.1 |
| cognoia | 10 | 10/10 | 260882 | 260882 | 34766 | 0.1615 | 7.4 | 47.2 |
