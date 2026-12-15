# Agentic benchmark 20261214-222033

model=sonnet reps=2 bare=False arms=cg-low, cg-default=/tmp/claude-1000/-mnt-dados-Projetos-cognoia/01f8b3c2-c18c-4267-916b-8cdd2e4c8c42/scratchpad/bin-old

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 12 | 12/12 | 145377 | 145377 | 48883 | 0.0662 | 2.9 | 23.1 |
| cg-default | 12 | 12/12 | 152510 | 152510 | 58249 | 0.0599 | 3.4 | 16.6 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 134374 | 134374 | 27422 | 0.1111 | 2.5 | 14.4 |
| cg-default | 2 | 2/2 | 114932 | 114932 | 16 | 0.048 | 2 | 13.5 |

### rumen-flow-pause

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 214920 | 214920 | 29176 | 0.0722 | 5.5 | 20.5 |
| cg-default | 2 | 2/2 | 195182 | 195182 | 1642 | 0.0699 | 4.5 | 20.1 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 75398 | 75398 | 45 | 0.0365 | 1 | 9.0 |
| cg-default | 2 | 2/2 | 75419 | 75419 | 66 | 0.0368 | 1 | 9.6 |

### previdia-locate-struck

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 178246 | 178246 | 27754 | 0.0716 | 3.5 | 50.3 |
| cg-default | 2 | 2/2 | 217742 | 217742 | 29622 | 0.079 | 5 | 26.1 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 114768 | 114768 | 67 | 0.0475 | 2 | 10.2 |
| cg-default | 2 | 2/2 | 115696 | 115696 | 449 | 0.0527 | 2 | 11.4 |

### previdia-flow-abstain

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| cg-low | 2 | 2/2 | 154557 | 154557 | 11 | 0.0581 | 3 | 34.3 |
| cg-default | 2 | 2/2 | 196088 | 196088 | 55416 | 0.0732 | 6 | 19.0 |
