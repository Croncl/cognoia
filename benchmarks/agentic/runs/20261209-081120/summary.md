# Agentic benchmark 20261209-081120

model=sonnet reps=1 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 164934 | 164934 | 26828 | 0.1132 | 3.5 | 8.4 |
| cognoia | 2 | 2/2 | 151424 | 151424 | 643 | 0.0555 | 3 | 13.2 |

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
