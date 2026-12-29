# O Cognoia vale a pena? Plano de teste e registro

Este plano responde a duas perguntas separadas, porque uma pode dar "sim" e a outra "não":

1. **Grafo e memória:** o agente acerta mais, ou gasta menos, com o Cognoia? Em que tipo de tarefa?
2. **Questboard:** delegar uma missão sai mais barato do que o agente principal fazer sozinho?

A regra de decisão está escrita **antes** dos testes. Não a mude depois de ver os números; se precisar mudar, anote a data e o motivo no fim deste arquivo.

## O que já se sabe (até 2026-12-28)

| Situação | Evidência | Força |
|---|---|---|
| Decisão de outra sessão, projeto sem registro de decisões | 0/5 sem, 5/5 com | boa, mas é uma pergunta só (p = 0,008) |
| Decisão de outra sessão, projeto com registro de decisões | 5/5 nos dois | empate |
| Resposta que atravessa várias funções | 2/5 contra 5/5 numa tarefa; 5/5 nos dois em outras duas | fraca (p = 0,17) |
| Nome óbvio ou valor literal | 5/5 nos dois; o Cognoia custava mais | boa: o grep basta |
| Construção com muitos arquivos | 4/5 contra 1/5; na repetição, 2/5 contra 4/5 | inconclusiva |
| Questboard | 19 missões concluídas, quase todas anotação de tipo ou docstring | não mede se compensa: nunca houve comparação |

Os valores de p são do teste exato de Fisher, bicaudal. Fonte: [runs/](../agentic/runs/) e [NEXT_STEPS.md](../agentic/NEXT_STEPS.md).

## Parte A: grafo e memória, em condições controladas

Usa o [run.py](../agentic/run.py), que já roda sessões reais com e sem o Cognoia.

1. Clone Rumen e previdIA_MBA nos commits fixados (comandos no início de [tasks.toml](../agentic/tasks.toml)).
2. Confira as checagens, sem gastar API: `python benchmarks/agentic/run.py validate benchmarks/agentic/tasks.toml`.
3. Refaça as 12 tarefas com a versão atual, nos dois braços e no mesmo run, com 10 repetições:

```bash
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --arm baseline --arm cognoia --reps 10 --model sonnet --max-usd 1
# em partes, se o limite do plano acabar:
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --resume benchmarks/agentic/runs/<data> --max-sessions 20
```

São 240 sessões. Pelas médias do run de 09/12, isso dá cerca de 70 minutos de sessão e o equivalente a uns US$ 20 de API, fora a indexação.

4. Acrescente pelo menos 3 tarefas de memória e 3 de fluxo antes de concluir algo sobre esses tipos. Hoje há 2 de memória. Escreva as tarefas **antes** de olhar como o Cognoia responde a elas.

**Por que 10 repetições:** com 5, só uma diferença extrema aparece (2/5 contra 5/5 dá p = 0,17). Com 10, 5/10 contra 10/10 já dá p = 0,03. Repetir a mesma tarefa não substitui ter tarefas diferentes.

## Parte B: grafo e memória, no trabalho real

O benchmark usa perguntas prontas. Esta parte mostra se o ganho aparece no dia a dia.

1. Antes de começar uma tarefa real, escreva em uma frase como saberá que ela ficou certa.
2. Sorteie o braço (`shuf -n1 -e com sem`). Não escolha: a tendência é usar o Cognoia nas difíceis.
3. No braço **sem**, trabalhe num clone à parte, onde você rodou `cognoia uninstall --yes`. Tire também do clone o `cognoia-memories-backup.jsonl` que o comando cria, senão o agente pode ler as memórias. Nunca rode isso na sua cópia de trabalho.
4. Comece uma sessão nova e, no fim, preencha uma linha do [registro.csv](registro.csv), inclusive quando der errado.

Meta: 40 tarefas, cerca de 20 por braço, em pelo menos 2 projetos. Compare por `tipo`, não só o total.

## Parte C: Questboard

O custo de uma missão inclui **escrever a missão e revisar a entrega**, não só a execução. Por isso o `cognoia quest stats` não basta. Ele também:

- conta como "de primeira" uma missão que foi bloqueada ou devolvida ao quadro, desde que não tenha sido rejeitada (Q-001 e Q-002);
- calcula o tempo desde o primeiro `claim`: a média do `local` é 73 min, mas a mediana é 6,6 min, porque duas missões ficaram paradas de um dia para o outro;
- não mostra as canceladas (4 de 23), nem tokens, nem quem fez a tarefa no fim.

**Desenho:** a mesma tarefa, a partir do mesmo commit, em até três braços:

| Braço | Quem faz |
|---|---|
| `direto` | o agente principal faz tudo |
| `quest-local` | o principal escreve e revisa; o modelo local executa |
| `quest-codex` | o principal escreve e revisa; o Codex executa |

Use 4 tarefas de cada tamanho:

| Tamanho | Exemplo | O que se espera (hipótese) |
|---|---|---|
| `trivial` | anotação de tipo, docstring | delegar custa mais do que fazer |
| `media` | função nova com teste, em 1 ou 2 arquivos | o ponto de virada pode estar aqui |
| `grande` | mudança em 3 ou mais arquivos | o modelo local falha; o Codex talvez compense |
| `lote` | 5 mudanças independentes e parecidas | é onde o quadro tem mais chance de ganhar |

São 16 tarefas e até 48 execuções. Regras:

- Prepare um teste para cada tarefa e não o mostre a nenhum agente. `acertou` é esse teste passar, não o `approve`.
- Alterne qual braço vem primeiro e use uma sessão nova por braço, para o principal não aproveitar o que aprendeu no anterior.
- Anote em `tokens_principal` a soma das sessões de escrita e revisão. Com `claude -p --output-format json`, o uso vem na resposta; no chat, use `/cost`.
- Em `min_pessoa`, só o tempo em que **você** ficou ocupado. Em `min_total`, do início ao merge.
- Anote também missões bloqueadas, canceladas ou refeitas por outro: contam como `acertou = nao`.

O `run.py` ainda não roda esses braços; por enquanto esta parte é manual.

## Regra de decisão

**Grafo e memória**, por tipo de tarefa:

- **Usar:** pelo menos 20 pontos percentuais a mais de acertos, ou o mesmo acerto com pelo menos 15% menos tokens por acerto.
- **Não usar:** o mesmo acerto com mais de 15% de tokens a mais.
- **Inconclusivo:** o resto. Continue coletando ou diga que não sabe.

**Questboard**, por tamanho, contra o braço `direto`:

- **Delegar:** o acerto cai no máximo 10 pontos **e** `tokens_principal` ou `min_pessoa` cai pelo menos 30%.
- **Não delegar:** o acerto cai mais que isso, ou escrever e revisar custa tanto quanto fazer.
- `min_total` só decide quando o prazo importa.

Com 4 tarefas por tamanho, a parte C só mostra diferenças grandes. Trate o resultado como direção, não como prova.

## Como preencher o registro

| Coluna | Valores |
|---|---|
| `tipo` | `localizar`, `chamadores`, `fluxo`, `memoria`, `modificar`, `construir` |
| `tamanho` | `trivial`, `media`, `grande`, `lote` |
| `braco` | `com`, `sem` (parte B); `direto`, `quest-local`, `quest-codex` (parte C) |
| `sorteado` | `sim` ou `nao`; tarefas com `nao` ficam fora da conta |
| `acertou` | `sim` ou `nao`, pelo critério escrito antes |
| `retrabalhos` | quantas vezes você precisou mandar corrigir |
| `tokens_principal`, `tokens_executor` | total com cache; vazio se não souber (não use 0) |
| `memoria_ajudou` | `sim`, `nao` ou `atrapalhou` (memória velha ou errada) |

O arquivo vai para o Git, e este repositório é público: não ponha segredo, nome de cliente nem trecho de código privado.

Resultados da parte A ficam em `../agentic/runs/<data>/summary.md`. Quando uma parte terminar, atualize a seção "Quando vale a pena" dos READMEs, **com os resultados ruins também**.

## Mudanças neste plano

- 2026-12-28: criado.
