# Próximos passos (pausa em 2026-12-12, retomar na semana de 2026-12-14)

Estado: otimizações do roteiro Ponytail feitas (BOM no hook, regras com fonte única, teto de
custo fixo, schemas −12%), benchmark agêntico rodando limpo em `/tmp/cognoia-bench`
(run `runs/20261209-084126`, sonnet, 5 repetições por braço). Run `20261209-081120` é
inválido (CLAUDE.md do cognoia vazou para os dois braços).

## Resultados até agora (Rumen, 5 tarefas)

| Tarefa | sem Cognoia | com Cognoia |
|---|---|---|
| localizar reparo de PDF | 5/5 · 109k | 5/5 · 135k |
| pausa após erro de cota (fluxo) | 2/5 · 446k por acerto | 5/5 · 167k |
| quem chama `abrir_pdfplumber` | 5/5 · 108k | 5/5 · 111k |
| mudar overlap padrão (prompt v2) | 5/5 · 136k | 5/5 · 165k |
| lembrar decisão do pikepdf | 0/5 | 5/5 · 358k |

Leitura: em busca de nome óbvio ou valor literal o grep basta e o Cognoia custa 3–24% a mais;
ganha em fluxo entre funções e em memória entre sessões.

## Resultados previdIA (5 tarefas)

| Tarefa | sem Cognoia | com Cognoia |
|---|---|---|
| localizar texto riscado | 5/5 · 165k | 5/5 · 195k |
| limites da API (fluxo) | 5/5 · 116k | 5/5 · 143k |
| condição de abstenção (fluxo) | 5/5 · 150k | 5/5 · 152k |
| reduzir folga para 80% (+ testes) | 5/5 · 230k | 5/5 · 307k |
| lembrar motivo dos 90% | 5/5 · 326k | 5/5 · 310k |

Total das 10 tarefas: sem Cognoia 42/50 · 224k por acerto; com Cognoia 50/50 · 204k por acerto.
No previdIA o Cognoia não trouxe acerto a mais e custou mais (até +33% no modify), e é mais
lento (17s vs 10s em média). O baseline acertou o recall do previdIA: conferir onde a sessão
de setup gravou a decisão (provavelmente um arquivo de decisões do próprio repo).

## 1. Benchmark (fazer primeiro)

1. ~~Recall do previdIA no baseline~~ (feito 2026-12-12): a sessão de setup gravou a decisão em
   `docs/DECISOES.md` (D-69), o registro de decisões do próprio repo. Justo: a vantagem de memória
   do Cognoia aparece em repos sem log de decisões (Rumen 0/5 vs 5/5); com log, empata.
2. ~~2 tarefas de construção~~ (feito 2026-12-12, checagem AST oculta em `checks/rumen_chain.py`):

   | Tarefa | sem Cognoia | com Cognoia |
   |---|---|---|
   | `rumen-build-senha`: senha até `abrir_pdfplumber` por chamadores de chamadores | 4/5 · 684k | **1/5** · 3.36M |
   | `rumen-build-dpi`: DPI do OCR de tabelas por todas as camadas | 5/5 · 240k | 5/5 · 269k |

   Resultado contrário ao esperado. No braço Cognoia o grafo quase não foi usado (1
   `inspect_context` e 9 a 13 Bash por sessão), e as respostas descrevem as mesmas mudanças
   que as do baseline. Com 5 repetições, 4/5 contra 1/5 não é significativo (Fisher p≈0,2).
   A saída da checagem não era guardada, então não dá para saber qual regra falhou. O
   `run.py` agora grava `check_note` (motivo da falha) e `runs/<stamp>/diffs/*.diff`.
   **Próximo:** rodar de novo só `rumen-build-senha` (10 sessões) para ver o motivo. Se for
   chamador esquecido, é exatamente o caso em que `inspect_context` (callers) deveria ajudar, e
   a skill precisa mandar usá-lo antes de editar. Se for detalhe da checagem, corrigir a
   checagem.
3. ~~Custo extra nas tarefas simples~~ (diagnosticado 2026-12-12): toda sessão do braço Cognoia
   gasta 1 turno num `ToolSearch` para carregar os schemas das tools MCP, que o Claude Code
   adia por padrão. Um turno custa ~30k tokens (o prompt do próprio Claude Code), o que bate
   com o custo extra: locate Rumen +26k (+0,6 turno), flow-limits +27k (+0,8), locate previdIA
   +30k (+0,8), modify Rumen +29k (+1,0). No modify do Rumen a sessão carrega as tools e nem
   as usa. **Correção planejada:** marcar `query_brain` e `inspect_context` com
   `_meta: {"anthropic/alwaysLoad": true}` (fastmcp `@mcp.tool(meta=...)`; Claude Code
   ≥ 2.1.285 as carrega de início, sem busca). Custo: ~1,5k caracteres de schema por turno,
   contra ~30k tokens de um turno. As outras 5 tools continuam adiadas. Medir antes/depois nas
   tarefas simples. **Só aplicar depois que o rerun de `rumen-build-senha` terminar**: o braço
   Cognoia usa a instalação editável desta pasta, então mudar o código no meio do run mistura
   versões.
4. Só depois dos números: enxugar SKILL.md (teto atual 5155 chars) e reavaliar.

Como rodar em partes (Pro): `uv run python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml
--resume benchmarks/agentic/runs/<stamp> --only <prefixo> --max-usd 1`. Se o limite do Pro acabar,
o run para sem registrar e continua com o mesmo comando.

## 2. Injeção pelo servidor MCP e publicação (depois do item 1)

1. Levar o essencial dos hooks para o próprio servidor MCP, para valer em qualquer agente
   (Antigravity, Codex, Cursor, clientes genéricos): regras no campo `instructions` do
   servidor; handoff e memórias relevantes na primeira chamada de tool da sessão. Medir no
   benchmark com os hooks desligados.
2. Verificar na documentação oficial se o Antigravity (e Codex/Cursor) têm hooks hoje; se
   tiverem, adaptador por agente para `cognoia hook <evento>`.
3. Publicar o servidor MCP: primeiro instalável sem clone (PyPI ou `uvx --from git+...`),
   depois listar no ModelScope como servidor local (stdio; não dá para hospedar: precisa do
   repo e do índice locais). Conferir os requisitos atuais do ModelScope. Só com OK explícito
   (publicação é pública).

## 3. Avaliar a análise effort-router + RAG-Anything (semana que vem, depois do item 1)

Arquivo local (não versionado): `cognoia-analise-effort-router-e-rag-anything.md` na raiz.
Objetivo: avaliar o que implementar como complemento do Cognoia, em passos seguros, e medir
cada mudança com este benchmark. Pontos de partida (seção 0.2 do arquivo):

- Medir tokens reais por turno (entrada, cache, saída, ferramentas) — parte já existe no
  benchmark; avaliar telemetria fora dele.
- `/cg` com `effort` no frontmatter (único caminho automático para esforço).
- Orçamento estrutural no `inspect_context`; vetores por `body_hash` com cache por conteúdo;
  indexação em duas fases (grafo/FTS já, vetores em segundo plano).
- Effort Advisor (`advise` → `gate` opt-in) com sinais do grafo; texto de embedding
  contextualizado; hooks mais baratos; subagente explorador barato.
- Conferir o Apêndice B ("o que validar antes de decidir") e o Apêndice C (descartes) antes
  de escolher.

Cada item escolhido: ADR em DECISIONS.md, teste de regressão, e rodada do benchmark antes/depois.

## 4. Ideias de projetos parecidos (depois do item 3)

Só ideias, sem copiar código (descrições não verificadas, licenças desconhecidas); registrar a
origem como foi feito com o Ponytail. Ordem:

1. Campo de alternativa rejeitada no `remember` (robrain, shadowgraph): o que foi descartado e
   por quê, mostrado no recall. Barato e reforça onde o Cognoia já ganha (memória). Cuidar do
   teto de caracteres das tools (ou usar o próprio `why`).
2. Guard de existência de símbolo (runecho) no PreToolUse, só em modo aviso: edição que cita
   função/constante que o grafo não conhece. Atenção a falso alarme (símbolo criado na mesma
   edição, bibliotecas externas).
3. Aviso no commit contra erro repetido (projectmem, memini): git hook consulta memórias de
   bugfix ancoradas aos símbolos alterados.

Depois, se sobrar tempo: rejeitar memória que cita código inexistente (Kage); índice
compartilhado entre worktrees (muninn, só o conceito); impacto de diff e testes (osnova).
Já existe no Cognoia: obsolescência por hash de assinatura/corpo, abstenção por
`recall_min_score`, importância adiada (ADR-023). Pedir os links de pstack e termo-nuclear.
Cada item: ADR, teste de regressão, benchmark antes/depois.

Referências (só nomes no GitHub, não verificadas): concorrentes para comparar desenho:
cq27-dev/rag-rat, DeusData/codebase-memory-mcp, kage-core/Kage, robo-cortex,
kyle641320/true-memory-fragments, kamysh/muninn, getdomovoi/osnova, layermap, graphpilot,
inth3shadows/runecho, adelinamart/robrain, LiLara-AI/shadowgraph, riponcm/projectmem,
lumayapartners/memini, ThumbGate, MongLong0214/commitlore. Medição: arsentev-ai/contextburn,
magna-nz/tallybook, token-meter, ondraulehla/mcpcost, KryptosAI/mcp-observatory, mcp-drill,
Tool Definition Quality Score (TDQS). Visibilidade: depois de publicar, PR numa lista
"awesome MCP" (seção Knowledge & Memory ou Developer Tools). Outros citados: cursor/plugins
(pstack), termo-nuclear.
