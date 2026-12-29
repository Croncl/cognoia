# Agentic benchmark 20261229-134501

model=sonnet (claude-sonnet-5-6) effort=medium reps=10 bare=False arms=notes, cognoia

tok/correct = all tokens spent (incl. failed runs) / correct answers. Lower is better.
Tokens count cache reads too, so they do not depend on run order. usd does: the first
session of a part pays to write the prompt cache, the next ones read it cheaply.

**Run inválido para comparar:** só o braço Cognoia alcançava o `pytest` deste repositório, e o braço `notes` gastou turnos procurando como rodar testes.

### All tasks

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 20 | 20/20 | 610942 | 610942 | 165907 | 0.3041 | 10.8 | 117.7 |
| cognoia | 20 | 20/20 | 361585 | 361585 | 96954 | 0.188 | 10.3 | 38.6 |

### memory-rumen-dpi

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 592464 | 592464 | 95629 | 0.3328 | 10.6 | 68.0 |
| cognoia | 10 | 10/10 | 301405 | 301405 | 59102 | 0.1993 | 8.6 | 37.3 |

### memory-previdia-margin

| | runs | correct | tok/correct | tok mean | tok sd | usd/correct | tools mean | sec mean |
|---|---|---|---|---|---|---|---|---|
| notes | 10 | 10/10 | 629419 | 629419 | 219557 | 0.2754 | 11.1 | 167.4 |
| cognoia | 10 | 10/10 | 421766 | 421766 | 91123 | 0.1766 | 12 | 39.9 |
