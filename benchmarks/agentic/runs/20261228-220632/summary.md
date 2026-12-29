# Agentic benchmark 20261228-220632

model=sonnet reps=2 bare=False arms=baseline, old=/tmp/claude-1000/-mnt-dados-Projetos-cognoia/5d270ae3-5ba8-4659-861a-be4111ffb0d9/scratchpad/bin-old, new=/tmp/claude-1000/-mnt-dados-Projetos-cognoia/5d270ae3-5ba8-4659-861a-be4111ffb0d9/scratchpad/bin-new

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 196408 | 196408 | 71221 | 0.0857 | 2.7 | 10.8 |
| old | 10 | 10/10 | 195015 | 195015 | 113345 | 0.0784 | 3.3 | 16.6 |
| new | 10 | 10/10 | 211324 | 211324 | 111961 | 0.0884 | 3.1 | 15.6 |

### previdia-locate-struck

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 199998 | 199998 | 35324 | 0.1123 | 3.5 | 13.1 |
| old | 2 | 2/2 | 145702 | 145702 | 31077 | 0.0725 | 3 | 17.6 |
| new | 2 | 2/2 | 130428 | 130428 | 363 | 0.0826 | 2 | 14.4 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 120532 | 120532 | 586 | 0.067 | 2 | 7.7 |
| old | 2 | 2/2 | 80900 | 80900 | 57 | 0.0516 | 1 | 7.0 |
| new | 2 | 2/2 | 80750 | 80750 | 64 | 0.0502 | 1 | 5.9 |

### previdia-flow-abstain

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 123436 | 123436 | 2563 | 0.0712 | 2 | 9.1 |
| old | 2 | 2/2 | 103356 | 103356 | 30769 | 0.0627 | 1.5 | 9.9 |
| new | 2 | 2/2 | 203388 | 203388 | 110930 | 0.0988 | 3.5 | 15.4 |

### previdia-modify-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 263510 | 263510 | 15677 | 0.1333 | 5 | 19.7 |
| old | 2 | 2/2 | 324610 | 324610 | 30193 | 0.1479 | 7 | 31.6 |
| new | 2 | 2/2 | 329534 | 329534 | 25354 | 0.1508 | 5.5 | 24.8 |

### previdia-recall-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 274564 | 274564 | 27191 | 0.0449 | 1 | 4.5 |
| old | 2 | 2/2 | 320506 | 320506 | 1716 | 0.0571 | 4 | 17.0 |
| new | 2 | 2/2 | 312523 | 312523 | 64232 | 0.0596 | 3.5 | 17.4 |
