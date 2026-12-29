# Agentic benchmark 20261229-063328

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

**`rumen-recall-repair` é inválida** (o braço sem Cognoia alcançou memória que não devia); o total abaixo a inclui. Os números válidos estão no [README](../../../../README.md#bateria-de-2026-12-29).

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 70 | 62/70 | 329516 | 291857 | 237053 | 0.1871 | 5.1 | 27.8 |
| cognoia | 70 | 70/70 | 286026 | 286026 | 287120 | 0.1515 | 5.4 | 34.9 |

### rumen-locate-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 110803 | 110803 | 12154 | 0.0561 | 1.9 | 6.0 |
| cognoia | 10 | 10/10 | 110236 | 110236 | 15802 | 0.0598 | 1.8 | 8.3 |

### rumen-flow-pause

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 124385 | 124385 | 12172 | 0.0666 | 2.1 | 7.7 |
| cognoia | 10 | 10/10 | 162900 | 162900 | 18144 | 0.0721 | 4.1 | 20.2 |

### rumen-callers

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 113496 | 113496 | 1329 | 0.0446 | 2 | 6.6 |
| cognoia | 10 | 10/10 | 85254 | 85254 | 16577 | 0.0383 | 1.2 | 6.7 |

### rumen-modify-overlap

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 178329 | 178329 | 26290 | 0.1077 | 3.2 | 16.6 |
| cognoia | 10 | 10/10 | 200996 | 200996 | 39524 | 0.0959 | 4 | 30.5 |

### rumen-recall-repair

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 3/10 | 1314344 | 394303 | 63425 | 0.191 | 1.5 | 7.9 |
| cognoia | 10 | 10/10 | 240560 | 240560 | 13069 | 0.0493 | 2 | 9.6 |

### rumen-build-senha

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 10/10 | 780888 | 780888 | 161082 | 0.5909 | 17.3 | 122.6 |
| cognoia | 10 | 10/10 | 961226 | 961226 | 110047 | 0.5716 | 17.4 | 139.7 |

### rumen-build-dpi

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 10 | 9/10 | 378658 | 340792 | 50605 | 0.2633 | 7.9 | 27.4 |
| cognoia | 10 | 10/10 | 241009 | 241009 | 47181 | 0.1736 | 7.4 | 29.1 |
