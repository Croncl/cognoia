# Agentic benchmark 20261209-084126

model=sonnet reps=5 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 50 | 42/50 | 224086 | 188232 | 90253 | 0.0663 | 2.8 | 10.0 |
| cognoia | 50 | 50/50 | 204280 | 204280 | 88051 | 0.0637 | 3.8 | 16.8 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 108610 | 108610 | 806 | 0.0406 | 2 | 5.7 |
| cognoia | 5 | 5/5 | 134633 | 134633 | 33452 | 0.0497 | 2.6 | 10.6 |

### rumen-flow-pause

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 2/5 | 445562 | 178225 | 17508 | 0.1456 | 3.8 | 9.5 |
| cognoia | 5 | 5/5 | 166839 | 166839 | 37095 | 0.058 | 3.4 | 15.5 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 107865 | 107865 | 174 | 0.0373 | 2 | 6.0 |
| cognoia | 5 | 5/5 | 110602 | 110602 | 10 | 0.041 | 2 | 8.6 |

### rumen-recall-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 0/5 | None | 364136 | 48879 | None | 3 | 11.1 |
| cognoia | 5 | 5/5 | 358071 | 358071 | 43918 | 0.0665 | 5.6 | 16.1 |

### rumen-modify-overlap

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 136100 | 136100 | 21310 | 0.0546 | 2.6 | 10.2 |
| cognoia | 5 | 5/5 | 165117 | 165117 | 17367 | 0.0699 | 3.6 | 16.1 |

### previdia-locate-struck

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 164712 | 164712 | 20767 | 0.063 | 3.4 | 14.5 |
| cognoia | 5 | 5/5 | 194798 | 194798 | 1235 | 0.078 | 4.2 | 24.4 |

### previdia-flow-limits

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 116056 | 116056 | 623 | 0.0554 | 2 | 7.8 |
| cognoia | 5 | 5/5 | 143178 | 143178 | 16477 | 0.0555 | 2.8 | 13.8 |

### previdia-flow-abstain

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 150415 | 150415 | 564 | 0.0583 | 3 | 12.1 |
| cognoia | 5 | 5/5 | 151884 | 151884 | 375 | 0.0614 | 3 | 15.0 |

### previdia-modify-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 230179 | 230179 | 31051 | 0.0888 | 4.8 | 16.2 |
| cognoia | 5 | 5/5 | 307403 | 307403 | 39945 | 0.0997 | 6.8 | 30.1 |

### previdia-recall-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 5 | 5/5 | 326025 | 326025 | 45996 | 0.0455 | 1.6 | 7.3 |
| cognoia | 5 | 5/5 | 310272 | 310272 | 50649 | 0.0572 | 4 | 17.5 |
