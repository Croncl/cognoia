# Agentic benchmark 20261229-063328

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=baseline, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

Em `rumen-recall-repair` os tokens não se comparam: ao salvar a decisão, o braço sem Cognoia gasta procurando o comando `cognoia`, que o `CLAUDE.md` do usuário manda usar.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| baseline | 70 | 67/70 | 302902 | 289920 | 236934 | 0.1699 | 5.0 | 27.3 |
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
| baseline | 10 | 8/10 | 475933 | 380747 | 80653 | 0.0442 | 0.4 | 3.9 |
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
