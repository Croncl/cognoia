# Agentic benchmark 20261229-063911

model=sonnet (claude-sonnet-5-6) effort=medium reps=3 bare=False arms=baseline, notes, cognoia
Sessions that hit --timeout, not counted above: resume-previdia-margin baseline rep0


tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 1/5 | 3564806 | 712961 | 227217 | 1.3628 | 8 | 145.5 |
| notes | 6 | 6/6 | 787435 | 787435 | 159758 | 0.2276 | 9.5 | 46.4 |
| cognoia | 6 | 6/6 | 656859 | 656859 | 87781 | 0.1725 | 8.5 | 51.0 |

### resume-rumen-dpi

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 3 | 1/3 | 1825956 | 608652 | 37001 | 0.7458 | 6.3 | 51.5 |
| notes | 3 | 3/3 | 747301 | 747301 | 136313 | 0.2464 | 9 | 38.6 |
| cognoia | 3 | 3/3 | 638761 | 638761 | 46935 | 0.1839 | 6.7 | 57.9 |

### resume-previdia-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 0/2 | None | 869425 | 349526 | None | 10.5 | 286.4 |
| notes | 3 | 3/3 | 827568 | 827568 | 200980 | 0.2088 | 10 | 54.2 |
| cognoia | 3 | 3/3 | 674957 | 674957 | 126800 | 0.1611 | 10.3 | 44.2 |
