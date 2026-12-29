# Próximos passos (pausa em 2026-12-12, retomar na semana de 2026-12-14)

**Plano atual para decidir se vale a pena, com o Questboard (2026-12-28):** [../vale-a-pena/README.md](../vale-a-pena/README.md).

Estado: otimizações do roteiro Ponytail feitas (BOM no hook, regras com fonte única, teto de
custo fixo, schemas −12%), benchmark agêntico rodando limpo em `/tmp/cognoia-bench`
(run `runs/20261209-084126`, sonnet, 5 repetições por braço). Run `20261209-081120` é
inválido (CLAUDE.md do cognoia vazou para os dois braços).

## Piloto de 2026-12-28: regra "grafo ou grep" (não adotada)

Runs `20261228-220630` (Rumen) e `20261228-220632` (previdIA): 10 tarefas (sem as 2 de construção), Sonnet,
2 repetições. `old` = o código do commit `8d592b2`; `new` = as regras passam a mandar valor exato e arquivo
conhecido direto para o grep, e o guard não avisa nesses casos.

| | sem Cognoia | `old` | `new` |
|---|---|---|---|
| Acertos | 18/20 | 20/20 | 20/20 |
| Tokens por acerto | 204k | **174k** | 185k |
| Tokens por tarefa (com a sessão de setup) | 184k | **174k** | 185k |
| Só localizar/fluxo/chamadores (6 tarefas) | 136k | **114k** | 125k |
| Só modificar (2 tarefas) | **208k** | 248k | 275k |

- **A versão atual parece economizar** (15% por acerto; 16% nas perguntas), ao contrário do run de 09/12.
  Com 2 repetições isso é indício, não prova.
- **A regra nova não ajudou.** No modify do Rumen nenhum braço usa o grafo, então não havia chamada a evitar.
  Fica no branch local `experimento/grafo-ou-grep` (texto do MCP encurtado depois do piloto).
- **O custo a mais está em modificar código**, em turnos de Bash. O `run.py` só guarda a contagem de tools, não
  os comandos: gravá-los é o próximo passo para achar a causa.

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

## 0. Rodada de 2026-12-21 (depois do ADR-082, pastas `cli/` e `quests/`)

Os repositórios Rumen e previdIA não estão nesta máquina (`.repos/` fica fora do Git), então só
rodaram as 2 tarefas de exemplo, sobre o próprio Cognoia (Sonnet, 3 repetições por braço).

| Tarefa | sem Cognoia | com Cognoia | com Cognoia + ADR-086 |
|---|---|---|---|
| `smoke-locate-bom` | 3/3 · 109k | 3/3 · 114k | (não refeito) |
| `smoke-flow-callers` | 3/3 · 134k | 3/3 · 178k | **3/3 · 75,6k** |

- Run `20261221-080211`: o `callers` deu 0/3 nos dois braços porque o padrão `expect` ainda
  pedia `mcp_server`, e o `remember` mudou para `tool_service.py` no ADR-048. As 12 respostas
  estavam certas e citavam `cli/memory.py`, então a reorganização não piorou nada. Corrigido o
  padrão e regradeado com o novo `run.py regrade` (sem sessões novas).
- O custo a mais do Cognoia no `callers` vinha de um bug: o `inspect_context` escondia chamadores
  diretos com grau alto (ADR-086). Corrigido; run `20261221-082337`: 1 tool, 2 turnos, 75,6k.
- Próximo: trazer `.repos/Rumen` e `.repos/previdIA_MBA` para esta máquina e refazer as 12
  tarefas com a correção, principalmente `rumen-callers` e as de fluxo.

## 1. Benchmark (fazer primeiro)

1. ~~Recall do previdIA no baseline~~ (feito 2026-12-12): a sessão de setup gravou a decisão em
   `docs/DECISOES.md` (D-69), o registro de decisões do próprio repo. Justo: a vantagem de memória
   do Cognoia aparece em repos sem log de decisões (Rumen 0/5 vs 5/5); com log, empata.
2. ~~2 tarefas de construção~~ (feito 2026-12-12, checagem AST oculta em `checks/rumen_chain.py`):

   | Tarefa | sem Cognoia | com Cognoia |
   |---|---|---|
   | `rumen-build-senha`: senha até `abrir_pdfplumber` por chamadores de chamadores | 4/5 · 684k | **1/5** · 3.36M |
   | `rumen-build-dpi`: DPI do OCR de tabelas por todas as camadas | 5/5 · 240k | 5/5 · 269k |

   No 1º run o braço Cognoia quase não usou o grafo e a saída da checagem não era guardada.
   O `run.py` agora grava `check_note` e `runs/<stamp>/diffs/*.diff`. **Rerun** só de
   `rumen-build-senha` (run `20261212-094928`, checagem corrigida para aceitar cópia reparada
   salva sem criptografia): sem Cognoia 2/5 · 1,26M por acerto; com Cognoia **4/5 · 714k**.
   A falha comum nos dois braços é um bug real e sutil (o PyMuPDF mantém a criptografia ao
   salvar a cópia reparada); todos acharam todos os chamadores. A tarefa mede mais leitura da
   semântica do PyMuPDF do que navegação no grafo. Com n=5 nenhuma diferença é significativa.
3. ~~Custo extra nas tarefas simples~~ (diagnosticado 2026-12-12): toda sessão do braço Cognoia
   gasta 1 turno num `ToolSearch` para carregar os schemas das tools MCP, que o Claude Code
   adia por padrão. Um turno custa ~30k tokens (o prompt do próprio Claude Code), o que bate
   com o custo extra: locate Rumen +26k (+0,6 turno), flow-limits +27k (+0,8), locate previdIA
   +30k (+0,8), modify Rumen +29k (+1,0). No modify do Rumen a sessão carrega as tools e nem
   as usa. **Correção planejada:** marcar `query_brain` e `inspect_context` com
   `_meta: {"anthropic/alwaysLoad": true}` (fastmcp `@mcp.tool(meta=...)`; Claude Code
   ≥ 2.1.285 as carrega de início, sem busca). Custo: ~1,5k caracteres de schema por turno,
   contra ~30k tokens de um turno. As outras 5 tools continuam adiadas. Medir antes/depois nas
   tarefas simples. **Aplicado (097b36a) e medido** (run `20261212-100309`, só braço Cognoia,
   5 reps, 20/20 corretas):

   | Tarefa | sem Cognoia | Cognoia antes | Cognoia depois |
   |---|---|---|---|
   | locate Rumen | 109k | 135k | **113k** |
   | callers Rumen | 108k | 111k | **97k** |
   | modify Rumen | 136k | 165k | 159k |
   | limites da API previdIA | 116k | 143k | **100k** |

   Restos: (a) em callers, 3 de 5 sessões ainda chamaram `ToolSearch` (+38k cada) mesmo com a
   tool já carregada: o CLAUDE.md e o SessionStart mandam "carregar com ToolSearch se adiado".
   Trocar o texto para só citar ToolSearch quando a tool não estiver na lista (item 4).
   (b) No modify o Cognoia nem usa o grafo (3 Bash); a diferença vem do prompt maior (skill +
   CLAUDE.md + hook). Isso é o alvo do item 4.
   **(a) aplicado (e6cff60)** e medido (run `20261212-103009`, 10/10 corretas): limites da API
   100k → **78k** (1 turno, só `Read`); callers 97k → 112k: o `ToolSearch` sumiu, mas as 5
   sessões passaram a conferir com 1 grep (que achou também o import em `__init__.py`). Soma
   das duas: 197k → 190k. Mantido: mandar carregar tool já carregada é desperdício certo; o
   grep de conferência é escolha do modelo.
4. ~~Enxugar SKILL.md~~ (avaliado 2026-12-12, **não fazer**): nenhuma sessão do benchmark
   invocou a skill; no Claude Code só a descrição dela fica no prompt, o corpo carrega sob
   demanda. Tokens por turno: sem Cognoia ~36,1k, com Cognoia ~37,7k (+1,6k, ~4%: bloco do
   CLAUDE.md, SessionStart, schemas das 2 tools, descrição da skill). O que pesa é o número
   de turnos (~37k cada): no modify Rumen os dois braços variam de 2 a 4 Bash, e a diferença
   de 136k vs 159k é essa variação, não o prompt. Cortar o corpo da skill não muda o custo.

Como rodar em partes (Pro): `uv run python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml
--resume benchmarks/agentic/runs/<stamp> --only <prefixo> --max-usd 1`. Se o limite do Pro acabar,
o run para sem registrar e continua com o mesmo comando.

## 2. Injeção pelo servidor MCP e publicação (depois do item 1)

**2.1 feito (1b046e8, ADR-041):** `instructions` no `initialize` (479 chars) e `session_context`
(handoff + regras globais) na 1ª resposta de tool, pulado se um hook SessionStart já rodou.
Custo no Claude Code (run `20261212-104555`, só braço Cognoia, 10/10 corretas): callers
112,3k → 112,9k, limites da API 77,8k → 78,0k (+0,3 a 0,5%, ~120–190 tokens por turno). O
ganho (handoff sem hooks) só aparece em cliente sem hooks: medir quando houver braço Codex.
**Hooks de Codex/Antigravity/Cursor (2.2): em espera.** Nenhum dos três está instalado nesta
máquina, então a configuração não pode ser testada. Com o 2.1 eles já recebem regras e handoff
pelo MCP; os hooks somariam só o recall por mensagem e o aviso antes do grep. Fazer quando um
deles estiver instalado, começando pelo Codex (mesmo formato do Claude Code).
**Qwen Code: feito (ADR-045).** Instalado aqui (0.28.4): skill, MCP e os três hooks em
`.qwen/settings.json`; servidor conferido com `qwen mcp list` (*Connected*). Falta uma sessão
interativa real para aprovar os hooks e ver o recall/guard no Qwen. Codex ganhou o MCP em
`.codex/config.toml` (sem teste ao vivo). O guard passou a reconhecer os nomes de tool do
Gemini/Qwen (antes nunca disparava no Gemini).

1. Levar o essencial dos hooks para o próprio servidor MCP, para valer em qualquer agente
   (Antigravity, Codex, Cursor, clientes genéricos): regras no campo `instructions` do
   servidor; handoff e memórias relevantes na primeira chamada de tool da sessão. Medir no
   benchmark com os hooks desligados.
2. ~~Hooks nos outros agentes~~ (pesquisado 2026-12-12): os três têm hooks hoje.
   - **Codex** (doc oficial, learn.chatgpt.com/docs/hooks): mesmos nomes e formato do Claude
     Code (`SessionStart`, `UserPromptSubmit`, `PreToolUse`; `matcher` + `hooks`;
     `hookSpecificOutput.additionalContext`). Arquivo `.codex/hooks.json` ou `[hooks]` no
     `config.toml`. Só carrega em projeto confiável e cada hook precisa ser aprovado com `/hooks`
     (a aprovação é por hash: mudar o hook pede nova aprovação). Os comandos `cognoia hook ...`
     atuais devem servir quase sem mudança; conferir o JSON de entrada.
   - **Antigravity** (doc oficial, antigravity.google/docs/hooks): `.agents/hooks.json` (onde o
     Cognoia já grava skill e MCP). Eventos `SessionStart`, `PreInvocation`, `PreToolUse`,
     `PostToolUse`, `PostInvocation`, `Stop`. Todo evento recebe `lastUserInput` (o prompt).
     Contexto entra por `injectSteps: [{"systemMessage": {"systemMessage": "..."}}]` em
     `SessionStart`/`PreInvocation`; `PreToolUse` só tem `decision` + `reason`. Formato do arquivo
     diferente: grupo nomeado → evento → lista (tools com `matcher`). Precisa de adaptador de saída.
   - **Cursor** (não verificado: a página oficial redireciona para docs.grok.com e não foi
     lida; fontes de terceiros): `.cursor/hooks.json` `{"version": 1, "hooks": {...}}`, eventos
     `sessionStart` (devolve `additional_context`), `beforeSubmitPrompt` (aparentemente só
     permite/bloqueia), `preToolUse`, `beforeReadFile`, `beforeMCPExecution`. Conferir na doc
     oficial antes de implementar.
   Ordem sugerida: Codex (quase de graça), Antigravity (adaptador), Cursor (após verificar).
   Mesmo com hooks, fazer o item 2.1: vale para qualquer cliente MCP.
3. Publicar o servidor MCP: primeiro instalável sem clone (PyPI ou `uvx --from git+...`),
   depois listar no ModelScope como servidor local (stdio; não dá para hospedar: precisa do
   repo e do índice locais). Conferir os requisitos atuais do ModelScope. Só com OK explícito
   (publicação é pública).

## 3. Análise effort-router + RAG-Anything — avaliada (2026-12-15)

A análise (arquivo local, já apagado) foi avaliada e virou ADR-051 (`/cg` com `effort: low`),
ADR-052 (vetores pela chave do texto, reuso por símbolo) e ADR-053 (grafo antes dos vetores).
Texto de embedding com caminho/classe foi testado e descartado (ADR-052). Ficaram em aberto,
sem prioridade: Effort Advisor, orçamento estrutural no `inspect_context`, hooks mais baratos,
subagente explorador barato.

Cada item escolhido: ADR em DECISIONS.md, teste de regressão, e rodada do benchmark antes/depois.

**Parte de documentos já feita (ADR-044, 2026-12-12):** PDF/Markdown/texto em chunks de ~600
tokens, `inspect_context` devolvendo o texto, `cognoia digest`. OCR e análise multimodal (o
núcleo do RAG-Anything) ficaram fora, como ferramenta externa opcional. Falta medir no
benchmark uma tarefa que dependa de um manual em PDF.

## 4. Ideias de projetos parecidos (depois do item 3)

Só ideias, sem copiar código (descrições não verificadas, licenças desconhecidas); registrar a
origem como foi feito com o Ponytail. Ordem:

1. ~~Campo de alternativa rejeitada no `remember`~~ (feito 2026-12-12, ADR-042) (robrain, shadowgraph): o que foi descartado e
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

**Arquitetura (feito 2026-12-14, ADR-046, ideia do gitdiagram sem o LLM):** aba Arquitetura,
`cognoia diagram` (texto/Mermaid/Markdown/JSON) e `graph_overview(mode="architecture")`, com
ciclos, camadas do `config.toml`, instabilidade e módulos grandes. Pendências do próprio
Cognoia que o diagrama mostrou, resolvidas no mesmo dia (ADR-047/048): os ciclos `indexer ⇄ refresh`
e `extract ⇄ sql_docs`, `storage/health.py` (virou `cognoia/health.py`) e `storage/db.py` (dividido
em mixins por assunto).
Ideia seguinte: o agente nomeia e descreve cada pasta uma vez e isso vira memória, mostrada na aba.

Referências (só nomes no GitHub, não verificadas): concorrentes para comparar desenho:
cq27-dev/rag-rat, DeusData/codebase-memory-mcp, kage-core/Kage, robo-cortex,
kyle641320/true-memory-fragments, kamysh/muninn, getdomovoi/osnova, layermap, graphpilot,
inth3shadows/runecho, adelinamart/robrain, LiLara-AI/shadowgraph, riponcm/projectmem,
lumayapartners/memini, ThumbGate, MongLong0214/commitlore. Medição: arsentev-ai/contextburn,
magna-nz/tallybook, token-meter, ondraulehla/mcpcost, KryptosAI/mcp-observatory, mcp-drill,
Tool Definition Quality Score (TDQS). Visibilidade: depois de publicar, PR numa lista
"awesome MCP" (seção Knowledge & Memory ou Developer Tools). Outros citados: cursor/plugins
(pstack), termo-nuclear.
