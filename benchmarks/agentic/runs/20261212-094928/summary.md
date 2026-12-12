# Agentic benchmark 20261212-094928

model=sonnet reps=5 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 2/5 | 1255791 | 502316 | 70264 | 0.5915 | 8.8 | 40.6 |
| cognoia | 5 | 4/5 | 714108 | 571287 | 64649 | 0.3345 | 12 | 52.5 |

### rumen-build-senha

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 2/5 | 1255791 | 502316 | 70264 | 0.5915 | 8.8 | 40.6 |
| cognoia | 5 | 4/5 | 714108 | 571287 | 64649 | 0.3345 | 12 | 52.5 |
