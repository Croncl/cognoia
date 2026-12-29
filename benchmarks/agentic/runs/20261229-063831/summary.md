# Agentic benchmark 20261229-063831

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 50 | 50/50 | 206489 | 206489 | 88034 | 0.0878 | 2.8 | 11.1 |
| cognoia | 50 | 50/50 | 202837 | 202837 | 101863 | 0.0793 | 3.4 | 22.2 |

### previdia-locate-struck

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 165610 | 165610 | 39962 | 0.1005 | 2.9 | 12.9 |
| cognoia | 10 | 10/10 | 165857 | 165857 | 979 | 0.0757 | 3.5 | 22.8 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 127172 | 127172 | 17489 | 0.0584 | 2.2 | 7.3 |
| cognoia | 10 | 10/10 | 88346 | 88346 | 16628 | 0.051 | 1.2 | 7.6 |

### previdia-flow-abstain

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 135287 | 135287 | 30519 | 0.0721 | 2.4 | 10.1 |
| cognoia | 10 | 10/10 | 132407 | 132407 | 52945 | 0.0666 | 2.4 | 13.3 |

### previdia-modify-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 309293 | 309293 | 39538 | 0.1562 | 5 | 19.7 |
| cognoia | 10 | 10/10 | 295358 | 295358 | 42446 | 0.139 | 5.8 | 41.0 |

### previdia-recall-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 295085 | 295085 | 53410 | 0.052 | 1.4 | 5.7 |
| cognoia | 10 | 10/10 | 332218 | 332218 | 43626 | 0.0642 | 4.2 | 26.3 |
