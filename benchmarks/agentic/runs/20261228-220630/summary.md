# Agentic benchmark 20261228-220630

model=sonnet reps=2 bare=False arms=baseline, old=/tmp/claude-1000/-mnt-dados-Projetos-cognoia/5d270ae3-5ba8-4659-861a-be4111ffb0d9/scratchpad/bin-old, new=/tmp/claude-1000/-mnt-dados-Projetos-cognoia/5d270ae3-5ba8-4659-861a-be4111ffb0d9/scratchpad/bin-new

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 8/10 | 214188 | 171351 | 99884 | 0.0959 | 2.2 | 9.8 |
| old | 10 | 10/10 | 152561 | 152561 | 56471 | 0.0684 | 2.6 | 17.6 |
| new | 10 | 10/10 | 158697 | 158697 | 67768 | 0.0578 | 2.4 | 16.0 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 114268 | 114268 | 120 | 0.1054 | 2 | 6.3 |
| old | 2 | 2/2 | 118530 | 118530 | 1420 | 0.1124 | 2 | 9.9 |
| new | 2 | 2/2 | 98932 | 98932 | 26473 | 0.0471 | 1.5 | 9.4 |

### rumen-flow-pause

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 142244 | 142244 | 30374 | 0.0692 | 2.5 | 8.6 |
| old | 2 | 2/2 | 158376 | 158376 | 95 | 0.0585 | 4 | 29.4 |
| new | 2 | 2/2 | 158706 | 158706 | 483 | 0.0586 | 3.5 | 28.2 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 113383 | 113383 | 2042 | 0.0451 | 2 | 7.0 |
| old | 2 | 2/2 | 77380 | 77380 | 16 | 0.0369 | 1 | 7.7 |
| new | 2 | 2/2 | 77294 | 77294 | 11 | 0.0361 | 1 | 6.4 |

### rumen-modify-overlap

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 2/2 | 151696 | 151696 | 38213 | 0.098 | 2.5 | 16.7 |
| old | 2 | 2/2 | 171427 | 171427 | 2886 | 0.0833 | 3 | 21.7 |
| new | 2 | 2/2 | 221304 | 221304 | 7349 | 0.0973 | 4 | 23.1 |

### rumen-recall-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 2 | 0/2 | None | 335163 | 134277 | None | 2 | 10.4 |
| old | 2 | 2/2 | 237090 | 237090 | 319 | 0.051 | 3 | 19.5 |
| new | 2 | 2/2 | 237248 | 237248 | 1182 | 0.0498 | 2 | 12.8 |
