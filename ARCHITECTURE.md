# ARCHITECTURE.md — Cognoia

> Especificação arquitetural do **Cognoia**: grafo estrutural de código + memória episódica versionada + embeddings locais multi-representação, integrado nativamente ao Git e aos principais agentes de código (Claude Code, Codex, Cursor, Gemini CLI, Antigravity).

---

## 1. Filosofia e Princípios

**Zero tokens externos para indexação.** Todo processamento de código — parsing AST, geração de embeddings, busca, staleness detection — acontece localmente. Nenhum fragmento de código é enviado para APIs externas durante indexação. Tokens de agentes são consumidos apenas na injeção de contexto, e somente em matches de alta confiança.

**O grafo é a memória de trabalho, não o contexto.** O agente não precisa carregar arquivos inteiros — ele consulta o grafo e recebe apenas o que precisa: assinatura de um símbolo, seus vizinhos diretos e as decisões históricas ancoradas nele. O contexto cresce cirurgicamente, não exponencialmente.

**Memória ancorada no código real.** Decisões e correções ficam ligadas a nós AST específicos. Quando o código muda, a âncora detecta automaticamente e marca a memória para revisão. Sem memória "podre" silenciosa.

**Dois bancos, responsabilidades distintas.** O grafo estrutural é cache reconstruível (`structure.db`). As memórias são conhecimento acumulado (`memory.db`). Nunca ficam no mesmo arquivo binário.

---

## 1.1 Origem dos Conceitos

| Projeto | O que o Cognoia aproveita | O que faltava nele |
|---|---|---|
| **Graphify** (Graphify-Labs) | AST determinístico via Tree-sitter (~40 linguagens), grafo NetworkX com comunidades, análise topológica (god nodes, caminhos, subsistemas), hooks `SessionStart`/`PreToolUse` como guarda | memória episódica, versionamento de decisões, staleness por diff, embeddings locais |
| **Graft** (AEndrix03) | SQLite com FTS5 (BM25) + sqlite-vec, fusão por Reciprocal Rank Fusion, confidence gating (`STRONG`/`WEAK`/`MISS`), ciclo de vida `recall`/`store`/`supersede`, auto-recall no `UserPromptSubmit` | compilador AST multi-linguagem, análise topológica, invalidação de memória ancorada no AST |
| **Engram** (Gentleman-Programming) | Memory Protocol (What/Why/Where/Learned), handoff de sessão, `topic_key`, sugestão de tópico, curadoria (`compare`/`judge`), doctor operacional | integração com grafo de código |
| **Ponytail** | ideias, sem código copiado: benchmark com sessões reais e cuidados de isolamento, robustez de hooks (BOM, entrada inesperada), checagem de que as cópias das regras por agente não divergem da fonte | grafo de código e memória (o Ponytail reduz o que o agente escreve; o Cognoia, o que ele lê) |

A especificação inicial completa (`primeiro.md`) foi removida por estar superada por este documento, pelo README e pelo código; ela continua no histórico do Git: `git show 096bbd2:primeiro.md`.

---

## 2. Eliminação de Redundâncias

| Redundância se usados separados | Solução Cognoia | Economia |
|---|---|---|
| Dois storages (`graph.json` + SQLite) | Dois SQLites especializados (`structure.db` + `memory.db`) com `ATTACH DATABASE` para queries cruzadas | Zero duplicação de nós; leitura pontual sem carregar JSON em RAM |
| Dois grafos desconexos | Grafo heterogêneo único: nós de código ligados a nós de memória por `ABOUT`, `FIXED_IN`, `CONSTRAINS`, `OBSERVED_IN` | Uma query devolve impacto estrutural e armadilhas históricas juntas |
| Dois conjuntos de hooks duplicados | Dispatcher único com orçamento de tokens por turno e gating rígido | Elimina injeção duplicada; latência pré-ação reduzida |
| ~15 tools MCP competindo no prompt | 8 tools consolidadas com schemas simples gerados por `fastmcp` | Centenas de tokens de definição de schema economizados por turno |
| Dois visualizadores | Um viewer local com filtro por camada: Estrutura, Memórias, Histórico | Interface única de inspeção e auditoria |

---

## 3. Modelo de Embeddings — BGE-M3 e Fallback FTS5

### 3.1 Multi-representação Local

- **Dense embeddings** (padrão `1024-dim` nativo do `BAAI/bge-m3`, configurável em `.cognoia/config.toml` para dimensões menores como `768`): busca semântica por similaridade de conceito.
- **Sparse embeddings** (léxico neural): captura termos exatos como nomes de função (`refresh_token`, `handle_packet`).
- **ColBERT late interaction** (opt-in `--rerank`): re-ranking de alta precisão sob demanda em empates `WEAK`, nunca na indexação.
- **Multi-lingual nativo e contexto de 8192 tokens:** cobre PT-BR, inglês e código misto sem truncar funções longas.
- **CPU e GPU automáticos:** `CUDA` → `MPS` → `CPU` no `FlagEmbedding` (`[vec]`), ou backend ONNX int8 na CPU sem `torch` (`[onnx]`, ~0,65 GB contra ~6,5 GB; `embedding_backend = "auto"` prefere o `FlagEmbedding` quando os dois estão instalados, pois o ONNX acerta ~2 pontos a menos, ADR-067). Vetores de outro backend não são comparados: até o reindex, a busca roda só lexical (`HybridRetriever._vectors_match`).
- **Só o texto novo é codificado:** cada vetor de código leva a chave do texto exato enviado ao modelo (com backend, modelo e dimensão). Símbolo sem mudança mantém o vetor; símbolo movido ou igual em outra branch recebe uma cópia (ADR-052, ADR-067). Trocar de backend limpa o espaço anterior e re-codifica sob demanda.
- **Grafo primeiro, vetores depois:** a indexação grava nós, ligações e métricas antes dos embeddings; se a fase dos vetores é interrompida, o grafo já está completo e a próxima execução calcula só os vetores pendentes (ADR-053).
- **Leitura em paralelo:** com 200 arquivos ou mais a processar, a extração tree-sitter roda em processos (`COGNOIA_INDEX_WORKERS`, padrão núcleos − 1, máximo 8) e volta na ordem dos arquivos; a resolução e a gravação seguem no processo principal. Se o pool falhar, o resto é lido em série (ADR-058).
- **Resolução por linguagem:** imports JS/TS pelo `package.json` do workspace e pelos `paths` do tsconfig; Rust pelo caminho do módulo (`crate::`, `self::`, `super::`, crates do workspace) e `Tipo::metodo` só para aquele tipo; C/C++ pelo caminho do `#include` (ADR-056, ADR-057).

### 3.2 Hierarquia de Backends

```text
Padrão:    BGE-M3 local (dense + sparse) + FTS5
Fallback:  FTS5-only via flag --no-vec (zero download, busca lexical pura)
Opt-in:    ColBERT como re-ranker pontual via flag --rerank
```

---

## 4. Arquitetura de Storage — Dois SQLites com `ATTACH`

### 4.1 `.cognoia/structure.db` — Cache Reconstruível
Sempre no `.gitignore`. Recriado por `cognoia index --full`. Contém: `index_state`, `files`, `code_nodes`, `code_edges`, `search_fts` e `search_fts_ids` (rowid de cada linha do FTS por entidade, ADR-068), `vec_dense` (opcional, quando `sqlite-vec` ativo) e `vec_dense_ids` (o mesmo mapa para o vec0, ADR-069), `vec_sparse`, `vec_keys` (chave do texto de cada vetor de código, ADR-052), `data_refs` (tabelas, índices, modelos e bibliotecas citados em cada arquivo, ADR-050).

### 4.2 `.cognoia/memory.db` — Conhecimento Acumulado
Opcional no `.gitignore` (commit direto para projetos pequenos ou export incremental via `.cognoia/memories.jsonl`). Contém: `memories`, `memory_links`, `vec_memory_dense` (opcional).

```sql
ATTACH DATABASE '.cognoia/memory.db' AS mem;

SELECT m.title, m.body, m.status
FROM mem.memories m
JOIN mem.memory_links ml ON ml.memory_id = m.id
JOIN code_nodes cn ON cn.id = ml.target_id
WHERE cn.name = 'refresh_token'
  AND m.status = 'active';
```

---

## 5. Integração com Git e Staleness em Dois Níveis

- **`pygit2`** como bridge nativo para `libgit2`: diff incremental entre `last_commit_sha` e `HEAD`, suporte a branches e worktrees sem parsing frágil de stdout.
- **Staleness nível 1 (`signature_hash` mudou):** nome, parâmetros, decoradores ou retorno alterados → memórias ancoradas recebem `status = 'stale'` imediatamente.
- **Staleness nível 2 (`body_hash` mudou, assinatura igual):** corpo da função alterado → memórias ancoradas recebem `status = 'needs_review'`.
- **Código que mudou de lugar (ADR-089):** antes de marcar `stale`, o índice procura o símbolo sumido pelo `body_hash`; se ele está em um único outro lugar, a âncora é reescrita e a memória continua `active` (`ast_engine/moves.py`).
- **Linhas citadas (ADR-095):** um alvo `arquivo.py:120-124` ancora no símbolo que contém as linhas e guarda o hash delas em `memory_links.cite`; se só o corpo mudou e as linhas continuam lá, a memória segue `active` (`memory_engine/citations.py`).
- **Memória de arquivo:** ancorada pelo caminho; editar o arquivo não a marca, apagá-lo marca `stale`.
- Memórias com `scope = 'global'` nunca sofrem staleness automático.

### 5.1 Isolamento por branch (regra obrigatória)

Cada branch tem **o seu próprio grafo**: todo nó de código tem id `branch:caminho::símbolo`, e `files`, `index_state` e as tabelas de busca são separados por branch.

- **Toda leitura de código filtra pela branch atual:** busca exata, FTS5, sparse e dense do retriever, recall do `UserPromptSubmit`, `inspect_context`, `trace_path`, `graph_overview`, viewer e diagnósticos. Um resultado de outra branch apontaria para código que não está no disco e levaria o agente a editar com base nele.
- **Memórias não são filtradas por branch:** são conhecimento. Uma decisão registrada na `main` continua valendo numa branch de feature criada a partir dela.
- **Grafo de branch apagada é removido** no próximo `cognoia index` (e reportado por `cognoia doctor --health` como `index:stale_branches`). Só é considerada apagada a branch que não existe **nem localmente nem em nenhum remoto**; a branch atual nunca é removida. A limpeza toca apenas `structure.db` (cache reconstruível), nunca `memory.db`.
- **`structure.db` nunca é versionado** (o `init` o coloca no `.gitignore`): se fosse, cada checkout restauraria o grafo de outra branch.
- Garantido por `tests/test_branch_isolation.py`, que monta duas branches com código diferente e falha se qualquer caminho de leitura devolver código da outra.

---

## 6. Busca Híbrida e Escopos de Memória

- **Estágio 1:** match exato em `code_nodes.name` → `STRONG` imediato.
- **Estágio 2:** busca paralela FTS5 BM25 + BGE-M3 sparse + BGE-M3 dense (`sqlite-vec`), fundida com Reciprocal Rank Fusion (RRF).
- **Estágio 3:** confidence gating (`STRONG`, `WEAK`, `MISS`).
- **Estágio 4:** re-ranking ColBERT sob demanda para desempate `WEAK`.

Escopos: `symbol` (âncora em `code_nodes`), `module` (âncora em `files`), `global` (sem âncora).

---

## 7. Ferramentas MCP e Política de Hooks

8 tools consolidadas via `fastmcp` (as quatro primeiras aceitam `source="<nome>"` para consultar uma fonte externa, ADR-054):
1. `inspect_context(target, depth=1)`
2. `query_brain(question, scope="all", limit=6)`
3. `trace_path(src, dst)`
4. `graph_overview(mode)` — `stats` | `hubs` | `clusters` | `diagnostics` (inclui código sem uso) | `architecture` | `data` | `health` | `impact` (git diff) | `tour`
5. `remember(kind, title, what, why, where, learned, targets, topic_key, scope, supersedes_id, body)`
6. `session_summary(goal, discoveries, completed, next_steps, files)`
7. `memory_ops(action, ...)` — `history` | `confirm` | `supersede` | `topics` | `suggest_topic` | `compare` | `judge`
8. `sources(action, origin, name, folder)` — `add` (job em segundo plano) | `status` | `list` | `vec`

**Fontes externas (ADR-054).** `sources.py`: outro repositório, pasta, dump do gitingest ou arquivo grande indexado pelo mesmo indexador, com os dados em `sources_home()/<nome>/data` (desvio por `config.register_data_dir`). Só grafo + FTS no ingest; vetores por pasta depois (`embed_source_folder`, nice 10).

**Diagrama Mermaid (ADR-093).** `ast_engine/diagram.py` desenha o mapa de `architecture.py`: `overview` (uma caixa por pasta, só as setas que contam a estrutura) e `per_file` (tudo).

**Arquitetura em níveis (ADR-065).** `ast_engine/architecture.py` agrupa o grafo por arquivo ou pasta (até 80 caixas). `scope` abre uma pasta e conta as ligações com fora dela; `edge_links` lista as chamadas por trás de uma seta (`/api/architecture/edge`); `per_file` de `impact.py` pinta o impacto. O grafo de uma pasta sai de `/api/graph?path=`, e acima de 50 mil símbolos o grafo inteiro devolve `needs_scope`. O diagnóstico fica em cache pelo mtime do banco e do `-wal`, lido antes de abrir a conexão.

**Impacto, papéis e tour (ADR-059 a ADR-061), sem LLM.** `ast_engine/impact.py` cruza os trechos do `git diff` (árvore de trabalho contra uma base, pygit2) com as linhas dos símbolos, anda o grafo ao contrário até 3 passos e aponta o que nenhum teste alcança (ADR-091). `ast_engine/roles.py` dá a cada arquivo e pasta um papel (ui, cli, api, core, data, util, config, test) só pelo caminho; é descritivo e não gera avisos. `ast_engine/tour.py` monta um roteiro determinístico: pontos de entrada, centros das maiores comunidades, tabelas e mais usados, um por arquivo, em ordem de chamada. Os três aparecem na CLI (`impact`, `tour`, `diagram`), no viewer (`/api/impact`, `/api/tour`, aba Arquitetura) e em `graph_overview`. A busca do viewer é aproximada e roda no navegador (ADR-062).

**Tipos e chamadas não ligadas (ADR-090).** Em Python, `x.foo()` segue o tipo de `x` quando o arquivo o diz (anotação, atribuição, `with`, `self`) e sobe pelas classes base (`ast_engine/py_types.py`). O que fica sem destino, embora o grafo tenha um `foo`, é contado em `unlinked_calls` e aparece no `inspect_context` e no `impact`: "ninguém chama" é diferente de "não deu para saber".

**Só o que piorou (ADR-092).** `ast_engine/regressions.py` compara as dependências entre arquivos com as de um commit ou do começo da sessão e relata ciclos e violações de camada novos: em `cognoia check`, na entrega de uma quest e na mensagem seguinte à edição.

Hooks unificados: `SessionStart` (~200 tokens de status + handoff de até ~300), `UserPromptSubmit` (~0,3 s, só busca textual + símbolos citados, sem modelo; injeta até ~300 tokens apenas de itens que passam no filtro de relevância e nada em mensagens sem conteúdo — ADR-028; só em mensagens do usuário, com nota mínima e sem repetir o que a sessão já recebeu — ADR-037), `PreToolUse` hook-guard (`Bash|Grep|Glob|Read`). Os hooks também mostram uma linha ao usuário (`systemMessage`), que lembra o comando `/cg <pergunta>` (`.claude/commands/cg.md`): em uso real, o pedido explícito do usuário foi a única forma confiável de o agente responder pelo grafo (ADR-032).

O hook aceita entrada com BOM UTF-8. Um JSON que não é objeto (`null`, lista, número) vale como entrada vazia (ADR-039).

**Custo fixo de contexto.** Schemas e descrições das tools entram em toda sessão. Por isso parâmetros opcionais de texto aparecem como `str = ""`, sem o `anyOf [string, null]`; a camada MCP converte `""` em `None` antes de chamar o `CognoiaToolService`, que não mudou. O `tests/test_context_budget.py` mantém um teto que só desce, salvo decisão registrada: 5459 caracteres para as 8 tools (subiu de 4603 com as fontes externas, ADR-054) e 5148 para o SKILL.md. A lógica das tools fica em `agents/tool_service.py`; `mcp_server.py` só registra os wrappers.

**Fonte única das regras.** `setup.py` gera a skill de cada agente copiando `src/cognoia/agents/SKILL.md`, e os blocos do `CLAUDE.md` e do `AGENTS.md` saem de `_CLAUDE_MD_BLOCK` e `_AGENTS_MD_BLOCK`. O `tests/test_rule_copies.py` falha se uma cópia divergir ou se uma regra essencial sumir.

**Medição ponta a ponta.** `benchmarks/agentic/run.py` roda sessões reais do Claude Code por braço (`baseline`, `cognoia`, versões candidatas por `NOME=BIN_DIR`) em cópias isoladas do repositório e reporta tokens por resposta correta, custo, tools e tempo. Complementa o `cognoia eval`, que mede só a busca.

---

## 8. Segurança das Memórias

O `memory.db` é versionado e pode ser público; as memórias entram direto no contexto do agente. Três defesas ([src/cognoia/memory_engine/safety.py](src/cognoia/memory_engine/safety.py), ADR-020):

1. **Sem segredos:** gravação e importação recusam chaves, tokens, chaves privadas e credenciais; `doctor` varre todas as versões e `--fix` mascara.
2. **Confiança local e humana:** só memórias criadas nesta máquina ou aprovadas por uma pessoa (`cognoia memory verify`) chegam ao agente. A aprovação vive em `.cognoia/trust.json` (fora do Git) com hash do conteúdo, nunca no arquivo compartilhado, e o agente não consegue aprovar. Nada é aprovado automaticamente.
3. **Memórias como dados:** hooks injetam dentro de `<cognoia-notes>` com aviso explícito; MCP retém o conteúdo de memórias não verificadas (`verified: false`); a skill proíbe agir só porque uma memória mandou.

---

## 9. Onde Fica Cada Dado

| Arquivo | Conteúdo | No Git? | Se apagar |
|---|---|---|---|
| `.cognoia/memory.db` | memórias e versões (conhecimento) | sim (com checkpoint do WAL após escritas, ADR-017) | perde as memórias |
| `.cognoia/config.toml` | configuração do projeto | sim | volta aos padrões |
| `~/.config/cognoia/config.toml` | agentes, executores e GPU desta máquina, para todos os projetos (ADR-087) | fora do repositório | os projetos voltam ao que têm no próprio `config.toml` |
| `.cognoia/eval.jsonl` | perguntas de avaliação da busca | sim | perde o conjunto de avaliação |
| `.cognoia/structure.db` | grafo por branch, busca, vetores, telemetria e registro de uso das memórias | não | reconstruído por `cognoia index --full` (uso e telemetria zeram) |
| `.cognoia/trust.json` | aprovações de memórias desta máquina | **nunca** | todas as memórias ficam não verificadas até nova revisão |
| `.cognoia/session_state.json` | estado da sessão atual dos hooks | não | recriado |

Medição e uso: `cognoia eval run` compara `fts`, `hybrid` e `rerank` sobre `eval.jsonl` (ADR-021); `cognoia memory usage` lê o registro local de uso (ADR-022), base de um futuro passo de importância e arquivamento, adiado com critérios (ADR-023).

---

## 10. Organização do Código

O código em `src/cognoia/` é dividido por domínio, não por tipo técnico (nada de `utils/` ou `handlers/` genéricos): o nome da pasta diz de que parte do sistema o arquivo é, e isso também deixa o grafo e os papéis (ADR-060) mais legíveis. Decisão em ADR-082.

| Pacote | Responsabilidade |
|---|---|
| `ast_engine/` | parsing Tree-sitter, indexação, grafo, arquitetura, impacto, papéis, tour, staleness, âncoras que seguem código movido (`moves`), tipos em Python (`py_types`), regressões de arquitetura (`regressions`) |
| `memory_engine/` | memórias: ciclo de vida, âncoras, busca híbrida, embeddings, protocolo, segurança, avaliação |
| `storage/` | os dois SQLites (`structure.db`, `memory.db`), vetores, telemetria, sync JSONL |
| `git_bridge/` | diff e Git hooks |
| `agents/` | integração com agentes: servidor MCP, hooks do Claude Code, setup por agente, onboarding |
| `quests/` | questboard: `board` (regras e banco), `cli` (`cognoia quest`), `runner` (`cognoia quest run`), `locks` (trava da GPU), `checks` (conferência do `submit` no Git e placar por agente, ADR-088) |
| `viewer/` | servidor web do `cognoia view` |
| `cli/` | entrada `cognoia` (Typer), um módulo por área: `project`, `sources`, `explore`, `memory`, `agents`, `evaluation`; `_common` tem o `app`, o console e as opções |
| `config.py`, `health.py`, `sources.py`, `fault.py` | configuração, `doctor`, fontes externas (`ingest`), injeção de falhas para testes |

Os `__init__.py` dos pacotes não reexportam nada (a exceção é `cli/__init__.py`, que exporta só o `app` do entry point): importa-se do módulo que define o nome (`from cognoia.quests.board import QuestBoard`). Assim, importar uma parte não carrega as outras, e o grafo mostra a dependência real.
