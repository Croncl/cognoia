# DECISIONS.md — Registro de Decisões Arquiteturais e Verificação (Cognoia)

> Documento de registro das decisões técnicas tomadas durante a elaboração e implementação do **Cognoia** a partir da especificação inicial `primeiro.md` (removida; consulte com `git show 096bbd2:primeiro.md`), para auditoria e verificação posterior.

---

## Resumo Executivo da Implementação

- **Especificação de origem:** `primeiro.md`, no histórico do Git (`git show 096bbd2:primeiro.md`)
- **Arquitetura consolidada:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Plano por fases:** todas as 4 fases implementadas (Core Storage/Git/AST/CLI, Memory Engine/Hybrid Retriever, FastMCP/Hooks/Skill/Setup, Extratores SQL/Docs/Web Viewer).
- **Verificação automatizada atual:**
  - `uv run --offline ruff check src tests` → `All checks passed!`
  - `uv run --offline pytest -q` → **154 testes passando** (dez/2026, após os ADRs 013–045).

---

## Decisões Arquiteturais (ADRs)

### ADR-001 — Dimensão de Embeddings BGE-M3 (`1024-dim` padrão configurável) e Fallback `--no-vec`
- **Contexto:** a especificação inicial (`primeiro.md`) especificava `FLOAT[768]` nas tabelas `vec_dense` e `vec_memory_dense`, enquanto o modelo `BAAI/bge-m3` emite vetores densos de **1024 dimensões** por padrão.
- **Decisão:**
  - Padronizar `embedding_dim = 1024` em `CognoiaConfig` ([src/cognoia/config.py](src/cognoia/config.py)) e na flag `--dim` de `cognoia init`, permitindo configurar outras dimensões (ex.: `768`) via `.cognoia/config.toml`.
  - Em `BGEM3Embedder` ([src/cognoia/memory_engine/embeddings.py](src/cognoia/memory_engine/embeddings.py)), aplicar truncamento de prefixo + renormalização L2 quando `dim < 1024`.
  - Criar as tabelas virtuais `vec0` (`vec_dense` e `vec_memory_dense`) dinamicamente em [src/cognoia/storage/db.py](src/cognoia/storage/db.py) somente quando `sqlite-vec` está carregado e `--no-vec` não foi ativado, mantendo [structure.sql](src/cognoia/storage/structure.sql) e [memory.sql](src/cognoia/storage/memory.sql) compatíveis com modo FTS5-only.
- **Verificação:**
  - `sqlite-vec` (`vec0` + `MATCH ... AND k = ?`) testado em [tests/test_hybrid_retrieval.py](tests/test_hybrid_retrieval.py) com `FakeMultiRepEmbedder`.
  - **Pendente para verificação posterior:** validar carga e inferência com o modelo real `BAAI/bge-m3` (`uv sync --extra vec` com `FlagEmbedding`).

---

### ADR-002 — Fixação de `tree-sitter-language-pack>=0.7.0,<0.10.0` para Operação Offline
- **Contexto:** Ao testar `tree-sitter-language-pack==1.29.0`, `get_parser("python")` lançou `DownloadError` ao tentar baixar `parsers.json` de `github.com` em tempo de execução, violando o princípio offline-first do projeto.
- **Decisão:**
  - Fixar `"tree-sitter>=0.23.0,<0.25.0"` e `"tree-sitter-language-pack>=0.7.0,<0.10.0"` (resolvido para `0.9.0` no `uv.lock`) em [pyproject.toml](pyproject.toml), versão que empacota os parsers compilados diretamente na wheel local.
- **Verificação:** Parsing AST offline validado para código Python e notebooks `.ipynb` em [tests/test_incremental_git.py](tests/test_incremental_git.py), [tests/test_staleness_levels.py](tests/test_staleness_levels.py), [tests/test_notebook_extract.py](tests/test_notebook_extract.py) e [tests/test_mcp_budget.py](tests/test_mcp_budget.py).

---

### ADR-003 — `sqlite-vec` no Core vs `FlagEmbedding` no Extra `[vec]` e Filtro de Similaridade KNN
- **Contexto:** `sqlite-vec` é uma wheel pequena que habilita storage e busca vetorial em SQLite, enquanto `FlagEmbedding` puxa `torch`/modelos pesados (~GB). Além disso, verificou-se em teste que queries `MATCH ... AND k = ?` do `sqlite-vec` sempre retornam `k` vizinhos mesmo quando os vetores são ortogonais/irrelevantes.
- **Decisão:**
  - Incluir `sqlite-vec>=0.1.6` em `dependencies` no [pyproject.toml](pyproject.toml) e manter `FlagEmbedding>=1.3.0` no extra opcional `[vec]`.
  - Aplicar filtro `min_similarity: float = 0.48` (`1 / (1 + distance) >= 0.48`) em `search_code_dense` e `search_memory_dense` ([src/cognoia/storage/db.py](src/cognoia/storage/db.py)) para descartar ruído KNN de vetores ortogonais e preservar o gating `MISS`.
- **Verificação:** Confirmado em `test_exact_symbol_and_rrf_with_sqlite_vec` ([tests/test_hybrid_retrieval.py](tests/test_hybrid_retrieval.py)), onde query inexistente retorna `confidence == "MISS"`.

---

### ADR-004 — Dois SQLites (`structure.db` + `memory.db`), `ATTACH DATABASE` e Integridade Incremental
- **Contexto:** Manter grafo reconstruível separado do histórico append-only de decisões sem duplicar dados nem perder arestas em atualizações incrementais.
- **Decisão:**
  - `structure.db` (no `.gitignore`) e `memory.db` conectados com `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000` e `ATTACH DATABASE '...' AS mem` para joins entre `mem.memories`, `mem.memory_links` e `code_nodes`.
  - Em `replace_file_nodes` ([src/cognoia/storage/db.py](src/cognoia/storage/db.py)), preservar arestas de entrada (`dst_id`) cujos símbolos sobrevivem à edição do arquivo, removendo apenas arestas de saída (`src_id`) do arquivo reindexado e arestas para nós excluídos.
  - Em `get_memory_history`, separar `visited_back` e `visited_fwd` ao caminhar pela cadeia `supersedes_id` para evitar que o próprio nó de origem bloqueie a travessia para frente.
  - Sincronização em equipe via [src/cognoia/storage/sync_jsonl.py](src/cognoia/storage/sync_jsonl.py) ordenada deterministicamente por ULID (`id`).
- **Verificação:** Validado em [tests/test_storage_and_sync.py](tests/test_storage_and_sync.py) e [tests/test_hybrid_retrieval.py](tests/test_hybrid_retrieval.py).

---

### ADR-005 — Detecção de Comunidades via NetworkX Louvain (sem Dependência C++ Obrigatória)
- **Contexto:** a especificação inicial (`primeiro.md`) citava Leiden, que normalmente requer `igraph`/`leidenalg` compilados.
- **Decisão:** Utilizar `nx.algorithms.community.louvain_communities(undirected, seed=42)` do `networkx` com fallback para `nx.connected_components` em [src/cognoia/ast_engine/graph_ops.py](src/cognoia/ast_engine/graph_ops.py), mantendo instalação leve e determinística.
- **Verificação:** Validado via `graph_overview("clusters")` em [tests/test_mcp_budget.py](tests/test_mcp_budget.py).

---

### ADR-006 — Git Bridge via `pygit2` e Staleness em Dois Níveis (`stale` vs `needs_review`)
- **Decisão:**
  - Usar `pygit2` (`libgit2`) em [src/cognoia/git_bridge/diff.py](src/cognoia/git_bridge/diff.py) para diffs entre commits, detecção de alterações no working tree, suporte a `HEAD` unborn/detached e instalação não-destrutiva de hooks Git com marcadores `COGNOIA HOOK START/END` ([src/cognoia/git_bridge/hooks.py](src/cognoia/git_bridge/hooks.py)).
  - Calcular `signature_hash` (apenas assinatura/decoradores/parâmetros/retorno) separado de `body_hash` (bloco completo) em [src/cognoia/ast_engine/extract.py](src/cognoia/ast_engine/extract.py).
  - Em [src/cognoia/ast_engine/staleness.py](src/cognoia/ast_engine/staleness.py): mudança em `signature_hash` (ou remoção de nó) → `stale`; mudança apenas em `body_hash` → `needs_review`; memórias com `scope = 'global'` nunca sofrem invalidação automática.
- **Verificação:** Validado em [tests/test_incremental_git.py](tests/test_incremental_git.py) e [tests/test_staleness_levels.py](tests/test_staleness_levels.py).

---

### ADR-007 — Pipeline Híbrido em 4 Estágios e Perfis de Busca
- **Decisão:**
  - Implementar em [src/cognoia/memory_engine/retriever.py](src/cognoia/memory_engine/retriever.py):
    1. **Estágio 1:** Match exato em `code_nodes.name` → `STRONG` imediato (`score = 1.0`).
    2. **Estágio 2:** FTS5 BM25 + sparse (`vec_sparse`) + dense (`sqlite-vec`) fundidos com RRF (`RRF_K = 60`).
    3. **Estágio 3:** Confidence gating com `strong_threshold = 0.025` e `weak_threshold = 0.012`.
    4. **Estágio 4:** Re-ranking ColBERT sob demanda (`rerank=True`) apenas quando `confidence == "WEAK"` e a diferença entre os 2 melhores candidatos é `<= 0.006`, promovendo para `STRONG` se `colbert >= 0.65`.
  - Criar o perfil `fast_prompt_recall` (apenas FTS5 + sparse, sem dense/ColBERT) para o hook `UserPromptSubmit`.
- **Verificação:** Validado em [tests/test_hybrid_retrieval.py](tests/test_hybrid_retrieval.py) e [tests/test_mcp_budget.py](tests/test_mcp_budget.py).

---

### ADR-008 — 6 Tools MCP Consolidadas, Orçamento de Tokens nos Hooks e Setup Multi-Agente
- **Decisão:**
  - Desacoplar a lógica pura em `CognoiaToolService` dos wrappers `@mcp.tool()` em `FastMCP("cognoia")` ([src/cognoia/agents/mcp_server.py](src/cognoia/agents/mcp_server.py)), permitindo testes unitários diretos e supressão de god nodes (`hub_degree_threshold = 12`) em `inspect_context`.
  - Em [src/cognoia/agents/claude_hooks.py](src/cognoia/agents/claude_hooks.py), limitar `SessionStart` a `200` tokens e `UserPromptSubmit` a `300` tokens (com `0` tokens em `MISS`/`WEAK`), além de rastrear `graph_queried` e `read_counts` em `.cognoia/session_state.json` para o hook-guard `PreToolUse` (sem bloquear leituras com `offset`/`limit`/`start_line`).
  - Em [src/cognoia/agents/setup.py](src/cognoia/agents/setup.py), gerar/mesclar configurações sem sobrescrever arquivos existentes do usuário para `claudecode`, `codex`, `cursor`, `gemini` e `antigravity`.
- **Verificação:** Validado em [tests/test_mcp_budget.py](tests/test_mcp_budget.py). **Pendente para verificação posterior:** testar handshake stdio real do `cognoia mcp` conectado a um cliente externo (Claude Code / Cursor / Gemini CLI).

---

### ADR-009 — Extratores SQL/Docs/Notebooks e Visualizador Web Autossuficiente
- **Decisão:**
  - Notebooks `.ipynb` ([src/cognoia/ast_engine/extract.py](src/cognoia/ast_engine/extract.py)): extraem `notebook_cell`, `doc_section`, símbolos Python internos (ignorando magics `%`/`!`), arestas `DOCUMENTS` e `CELL_USES`.
  - Schemas SQL e Docs ([src/cognoia/ast_engine/sql_docs.py](src/cognoia/ast_engine/sql_docs.py)): extraem tabelas/views (`REFERENCES`), `doc_section` de Markdown (`DOCUMENTS`), páginas PDF via `pypdf` opcional e arestas `QUERIES` quando código referencia tabelas indexadas.
  - Viewer local ([src/cognoia/viewer/server.py](src/cognoia/viewer/server.py)): servidor `ThreadingHTTPServer` da biblioteca padrão servindo HTML/JS embarcado e APIs JSON (`/api/graph`, `/api/history/<id>`) com filtros por camada (**Estrutura**, **Memórias**, **Histórico**), sem exigir instalação de servidor web externo.
- **Verificação:** Validado em [tests/test_notebook_extract.py](tests/test_notebook_extract.py) e [tests/test_sql_docs_and_viewer.py](tests/test_sql_docs_and_viewer.py).

---

---

### ADR-010 — Análise Topológica de Diagnóstico (`betweenness`, ciclos SCC, fan-in/out, distâncias e hotspots)
- **Contexto:** Apenas `degree_score` e `shortest_path` não distinguiam nós-ponte críticos, dependências circulares, acoplamento assimétrico (`fan-in` vs `fan-out`), distâncias excessivas entre módulos ou risco combinado entre centralidade estrutural e memórias frágeis.
- **Decisão e Motivo de Cada Análise** ([src/cognoia/ast_engine/graph_ops.py](src/cognoia/ast_engine/graph_ops.py)):
  1. **Dependências Circulares via Tarjan SCC (`nx.strongly_connected_components`):** opera em $O(V + E)$ evitando explosão combinatória de `simple_cycles`, extraindo um ciclo representativo mínimo por SCC. Filtra por padrão arestas `IMPORTS` e chamadas/heranças `EXTRACTED` (excluindo `INFERRED` por padrão, com opt-in `--include-inferred`) para evitar falsos ciclos por homônimos (`get`, `run`).
  2. **Centralidade de Intermediação (`betweenness_centrality`) e Proximidade (`closeness_centrality`):** identifica nós-ponte (*chokepoints*) pelos quais passam muitos caminhos mínimos entre subsistemas. Usa cálculo exato até `400` nós e amostragem determinística (`k = 100`, `seed = 42`) acima disso para manter baixa latência.
  3. **Acoplamento Direcional (`in_degree` vs `out_degree`):** separa *high fan-in* (contratos/utilitários de alto risco de regressão) de *high fan-out* (orquestradores / *God Functions* candidatos à decomposição).
  4. **Distâncias, Diâmetro e Pares Distantes:** mede `avg_shortest_path`, `diameter` e pares com distância `>= 3` no maior componente conexo (com amostragem acima de `250` nós), sinalizando cadeias de chamada longas ou indiretas demais.
  5. **Fronteiras de Comunidade (`cross_community_ratio` e `cross_community_bridges`):** mede a proporção de arestas que cruzam comunidades Louvain distintas para detectar vazamentos de camada.
  6. **Hotspots Estruturais × Memórias (`ATTACH` `memory.db`):** cruza nós centrais/cíclicos com memórias `stale`, `needs_review` ou `bugfix` em `memory.db`, priorizando onde mudanças têm maior risco histórico e estrutural simultaneamente.
  7. **Sugestões Acionáveis (`suggestions`):** gera recomendações estruturadas (`severity`, `category`, `targets`, `message`, `suggested_action`) consumíveis diretamente por humanos e agentes de IA.
- **Recuperação e Legibilidade pelos Agentes (Claude Code, Antigravity, Codex, Cursor, Gemini CLI):**
  - **Zero inflação de schema MCP:** em vez de adicionar uma 7ª tool MCP, o diagnóstico foi exposto no `mode="diagnostics"` da tool existente `graph_overview` ([src/cognoia/agents/mcp_server.py](src/cognoia/agents/mcp_server.py)), preservando o orçamento de definição de schemas no prompt.
  - **Perfil automático em `inspect_context`:** cada chamada de inspeção já inclui `centrality` (`in_degree`, `out_degree`, `betweenness`) do símbolo alvo para orientar decisões de refatoração sem chamada extra.
  - **CLI e Viewer:** comando `cognoia doctor [--json]` ([src/cognoia/cli/project.py](src/cognoia/cli/project.py)), endpoint `/api/diagnostics` no [src/cognoia/viewer/server.py](src/cognoia/viewer/server.py) e instrução explícita em [src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md) e [src/cognoia/agents/setup.py](src/cognoia/agents/setup.py).
  - **Impacto esperado:** acelera o debug de ciclos de importação/acoplamento, torna refatorações mais seguras ao expor *blast radius* e gargalos antes da edição, e entrega aos agentes JSON compacto pré-interpretado (evitando despejar matrizes ou listas extensas de centenas de nós no contexto).
- **Verificação:** validado por [tests/test_graph_diagnostics.py](tests/test_graph_diagnostics.py) cobrindo ciclos `IMPORTS`, chokepoint `betweenness`, `in_degree`/`out_degree`, `risk_hotspots` via `ATTACH`, `graph_overview("diagnostics")`, `cognoia doctor --json` e `/api/diagnostics`.

---

### ADR-011 — Versionamento de Schema (`PRAGMA user_version`), Backfill Vetorial e Resolução Escopada de Imports/Calls
- **Contexto:** Antes de inicializar o Cognoia em projetos reais, identificaram-se quatro pontos de robustez: (1) evolução futura do schema de `memory.db` e troca de `embedding_dim` sem perda de dados; (2) preenchimento automático de vetores em `vec_memory_dense` ao sair do modo `--no-vec`; (3) redução de falsos positivos `INFERRED` em `CALLS` e suporte a imports relativos (`.mod`, `..pkg.mod`, `./mod`); e (4) validação real de schemas JSON gerados pelo `FastMCP`.
- **Decisão:**
  - **Versionamento e migração de `vec0` ([src/cognoia/storage/db.py](src/cognoia/storage/db.py)):** definir `STRUCTURE_SCHEMA_VERSION = 1` e `MEMORY_SCHEMA_VERSION = 1` via `PRAGMA user_version`, e recriar `vec_dense` / `vec_memory_dense` automaticamente via `_ensure_vec0_table` caso `FLOAT[{embedding_dim}]` mude, preservando integralmente as tabelas `memories` e `memory_links`.
  - **Backfill de memórias ([src/cognoia/ast_engine/indexer.py](src/cognoia/ast_engine/indexer.py)):** `index_repository` consulta `get_memories_missing_dense_vec()` e popula `vec_memory_dense` para memórias não-superseded criadas enquanto o projeto estava em modo `--no-vec` (ou após mudança de `embedding_dim`).
  - **Imports relativos e `CALLS` escopados ([src/cognoia/ast_engine/extract.py](src/cognoia/ast_engine/extract.py), [src/cognoia/ast_engine/indexer.py](src/cognoia/ast_engine/indexer.py)):** `_collect_imports` preserva prefixos relativos (`.`/`..`, `./`/`../`) e `_resolve_raw_edges` resolve `IMPORTS` relativos com `_resolve_relative_import`, priorizando para `CALLS`/`INHERITS` definições no mesmo arquivo ou em módulos importados (`EXTRACTED`) e filtrando homônimos ambíguos (`len(repo_hits) > 3`).
  - **Validação real dos schemas MCP ([tests/test_mcp_budget.py](tests/test_mcp_budget.py)):** `asyncio.run(mcp.list_tools())` verifica registro e schema JSON (`parameters`) das 6 tools no `FastMCP`.
- **Verificação:** coberto por `test_schema_version_dim_migration_and_memory_backfill` ([tests/test_storage_and_sync.py](tests/test_storage_and_sync.py)), `test_relative_imports_and_scoped_calls_resolution` ([tests/test_incremental_git.py](tests/test_incremental_git.py)) e `test_mcp_six_tools_and_token_budgets` ([tests/test_mcp_budget.py](tests/test_mcp_budget.py)).

---

### ADR-012 — Telemetria Local de Tokens e Economia Estimada (`telemetry_events`)
- **Contexto:** Necessidade de acompanhar o consumo real de contexto do Cognoia e estimar a economia em relação à leitura integral de arquivos sem inflar schemas MCP nem simular precisão absoluta onde o comportamento do LLM é não-determinístico.
- **Decisão:**
  - **Storage em `structure.db` (`STRUCTURE_SCHEMA_VERSION = 2`):** tabela `telemetry_events` ([src/cognoia/storage/structure.sql](src/cognoia/storage/structure.sql)) armazena `event_type`, `tokens_delivered`, `baseline_tokens`, `tokens_saved_est`, `gated_skip`, `guard_redirect` e `created_at` — mantendo `memory.db` e o Git livres de ruído operacional.
  - **Metodologia explícita (exato vs. estimado):**
    - *Exato:* `tokens_delivered` (payload + fatia `[start_line, end_line]` em `inspect_context`, ou texto injetado em `SessionStart`/`UserPromptSubmit`), `gated_skips` (prompts `MISS`/`WEAK` suprimidos a `0` tokens) e `guard_redirects` (`PreToolUse` redirecionando `Glob`/`Grep` ou `Read` repetido).
    - *Estimado:* `baseline_tokens` compara contra o tamanho integral (`bytes / 4`) dos arquivos tocados em `inspect_context`/`query_brain`/`prompt_recall` (e `token_budget_prompt` para gating `MISS`/`WEAK`). Em `trace_path`, `graph_overview` e `session_start`, `tokens_saved_est = 0` para não inflar economia artificialmente.
  - **Zero overhead nos agentes:** nenhuma informação de telemetria é retornada nos payloads MCP; a visualização é exclusivamente local para humanos via `cognoia stats [--json]` ([src/cognoia/cli/project.py](src/cognoia/cli/project.py)) e `/api/graph` no viewer ([src/cognoia/viewer/server.py](src/cognoia/viewer/server.py)).
- **Verificação:** coberto por [tests/test_telemetry.py](tests/test_telemetry.py).

### ADR-013 — Memory Protocol, Tópicos, Handoff de Sessão, Curadoria e Doctor Operacional (conceitos do Engram)
- **Contexto:** Memórias sem formato viravam diário ("tentei refatorar auth"); sessões longas perdiam o fio após timeout ou compactação; assuntos recorrentes geravam memórias contraditórias; problemas no SQLite eram silenciosos.
- **Decisão:**
  - Corpo canônico **What / Why / Where / Learned** ([src/cognoia/memory_engine/protocol.py](src/cognoia/memory_engine/protocol.py)); `remember` aceita os quatro campos e avisa lacunas.
  - **`topic_key`** (`area/assunto`) agrupa um assunto: salvar com a mesma chave substitui a versão anterior (`topic_key` agrupa, `supersedes_id` versiona). `suggest_topic` evita fragmentação; `compare`/`judge` resolvem sobreposições (`supersedes`, `duplicate`, `related`, `unrelated`).
  - **`session_summary`** grava o handoff (objetivo, descobertas, concluído, próximos passos, arquivos); o hook `SessionStart` o reinjeta, inclusive após compactação (`source = "compact"`).
  - **`cognoia doctor --health [--fix]`** ([src/cognoia/storage/health.py](src/cognoia/storage/health.py)): integridade, schema, divergência do FTS5, órfãos, conflitos de tópico.
  - Sync em **chunks gzip append-only** (`sync export --format chunks`) para equipes sem conflito de merge. MCP passa a ter 7 tools (substitui as 6 do ADR-008).
- **Verificação:** [tests/test_memory_protocol.py](tests/test_memory_protocol.py).

### ADR-014 — Renomeio SynGraph → Cognoia e Skill Empacotada
- **Decisão:** pacote, CLI, pasta de dados (`.cognoia/`), servidor MCP, hooks e skill renomeados de uma vez; `.syngraph/` legado continua sendo lido como fallback ([src/cognoia/config.py](src/cognoia/config.py)). A skill do Memory Protocol passa a viver **dentro do pacote** ([src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md)): antes ela era lida relativa ao repositório e instalações fora de modo editável recebiam uma versão reserva de 12 linhas.
- **Consequência:** mover a pasta exige refazer `.venv`, `uv tool install -e` e `cognoia setup` (caminhos absolutos).
- **Verificação:** `test_setup_writes_the_full_packaged_skill` em [tests/test_uninstall.py](tests/test_uninstall.py); instalação a partir do GitHub em ambiente limpo.

### ADR-015 — Isolamento por Branch e Limpeza de Branches Apagadas
- **Contexto:** a busca híbrida (FTS5, sparse, dense) devolvia nós de qualquer branch; na `master` surgiam nós `main:` de arquivos apagados, que levariam o agente a editar com base em código fora do disco.
- **Decisão:** todo resultado de código é restrito à branch atual (prefixo `branch:` do id, pools de candidatos ampliados para compensar o filtro); memórias continuam valendo em todas as branches. `cognoia index` remove o grafo de branches inexistentes **localmente e em todos os remotos** (só `structure.db`); `doctor` reporta `index:stale_branches`. Detalhes em [ARCHITECTURE.md](ARCHITECTURE.md) §5.1.
- **Verificação:** [tests/test_branch_isolation.py](tests/test_branch_isolation.py), confirmado falhando quando o filtro é removido.

### ADR-016 — Comandos Idempotentes, Remoção Limpa e Git Hooks sem Bloqueio
- **Decisão:**
  - `init` em projeto já inicializado mantém `config.toml` e memórias, aplica só flags explícitas e indexa de forma incremental (reconstrução completa só se a configuração de vetores mudar).
  - `setup` **soma** seus hooks/MCP aos do usuário (antes substituía eventos inteiros do `.claude/settings.json`).
  - `cognoia uninstall` faz backup das memórias e remove apenas o que o Cognoia criou, para os 5 agentes.
  - Git hooks indexam **em segundo plano** com lock único por repositório (`.git/cognoia-index.lock`, mkdir portátil, laço até o HEAD estabilizar, lock abandonado expira em 2 h). Indexações concorrentes disputando o SQLite explicavam um `index --full` de 5 h com 1h46 de CPU.
- **Verificação:** [tests/test_uninstall.py](tests/test_uninstall.py), [tests/test_reinit_and_hook_lock.py](tests/test_reinit_and_hook_lock.py) (executa o script real do hook).

### ADR-017 — Checkpoint do WAL do `memory.db` após Escritas
- **Contexto:** o `memory.db` é versionado, mas memórias novas ficavam no `memory.db-wal` (ignorado pelo Git): com o servidor MCP e os hooks mantendo conexões, o SQLite nunca fazia o checkpoint automático, e os commits levavam memórias desatualizadas.
- **Decisão:** `CognoiaDB.close()` executa `PRAGMA wal_checkpoint(PASSIVE)` quando houve escrita em memórias ([src/cognoia/storage/db.py](src/cognoia/storage/db.py)); não bloqueia leitores.
- **Verificação:** [tests/test_memory_db_checkpoint.py](tests/test_memory_db_checkpoint.py), falha sem a correção.

### ADR-018 — Viewer Encerra ao Fechar a Aba (heartbeat)
- **Decisão:** cada aba envia `/api/ping` a cada 3 s e `/api/bye` (`sendBeacon`) ao fechar; o servidor encerra 30 s após a última aba sumir (recarregar não derruba), 90 s se a aba morrer sem aviso (abas ocultas são limitadas a ~1 ping/min pelo navegador), 10 min se nenhuma aba abrir. `--keep-alive` desativa. Python padrão + JS, sem dependência de sistema operacional.
- **Verificação:** [tests/test_viewer_autostop.py](tests/test_viewer_autostop.py) e teste manual com Chromium real (encerrou 31 s após fechar; reabrir em 10 s manteve o servidor).

### ADR-019 — Funções e Classes sem Uso (candidatos conservadores)
- **Contexto:** um protótipo baseado só em grau de entrada zero apontou 95 candidatos neste repositório, quase todos falsos (testes, comandos com decorador, dunders, callbacks, JS, overrides de biblioteca).
- **Decisão:** `find_unused_symbols` ([src/cognoia/ast_engine/graph_ops.py](src/cognoia/ast_engine/graph_ops.py)) exclui testes, símbolos decorados, dunders, métodos de classes que herdam de base externa e qualquer nome citado no código fora da própria definição. Só analisa a branch atual (lê os arquivos do disco). Lista de candidatos no `doctor`, viewer e `graph_overview(mode="diagnostics")`; nada é apagado. Na dúvida, considera usado.
- **Verificação:** [tests/test_unused_symbols.py](tests/test_unused_symbols.py) (3 mortos entre 7 vivos enganosos → exatamente os 3).

### ADR-020 — Segurança das Memórias: Segredos, Confiança Local e Memórias como Dados
- **Contexto:** o `memory.db` é versionado (este repositório é público) e as memórias entram direto no contexto do agente: um segredo salvo vaza, e uma memória maliciosa vinda de PR/import funcionaria como instrução (prompt injection).
- **Decisão** ([src/cognoia/memory_engine/safety.py](src/cognoia/memory_engine/safety.py)):
  - **Segredos:** padrões para chaves privadas, AWS, GitHub, Slack, `sk-…`, Google, JWT, senha em URL e atribuição de credencial com valor de alta entropia. `remember`/handoff recusam; importação descarta; `doctor` varre **todas as versões** (substituídas continuam no arquivo) e `--fix` mascara como `[REDACTED]`. Textos comuns de código (`refresh_token(user)`, `os.environ[...]`, `$API_TOKEN`) não disparam.
  - **Confiança local, nunca no arquivo compartilhado:** `.cognoia/trust.json` (gitignored) guarda id → hash do conteúdo das memórias criadas nesta máquina ou aprovadas por uma pessoa (`cognoia memory verify`). Guardar a marca no `memory.db` permitiria a quem o altera marcar a própria memória. Edição posterior invalida a aprovação. **Nada é aprovado automaticamente**, nem na primeira execução: um clone recém-feito com `memory.db` hostil é indistinguível de uma atualização (usuários existentes rodam `verify --all` uma vez).
  - **Só humanos aprovam:** o agente não tem como aprovar memórias (senão uma memória poderia pedir a própria aprovação).
  - **Retenção:** hooks não injetam memórias não verificadas e avisam a contagem; o MCP devolve título + `verified: false` e retém o conteúdo.
  - **Memórias como dados:** injeções dos hooks vão dentro de `<cognoia-notes>` com aviso explícito (tag de fechamento neutralizada no conteúdo); a skill proíbe agir só porque uma memória mandou.
- **Verificação:** [tests/test_memory_safety.py](tests/test_memory_safety.py) (7 testes; falham quando a verificação de confiança é desligada).

### ADR-021 — Medição da Recuperação (`cognoia eval`)
- **Contexto:** sem medir, não há como saber se vetores, reranking ou futuras mudanças ajudam.
- **Decisão:** conjunto de perguntas com respostas conhecidas em `.cognoia/eval.jsonl` (**versionado**: o time mede com o mesmo critério); acerto quando um resultado contém, no id ou título, um texto de `expect` (robusto a branch e linhas). Métricas hit@1/3/k, MRR e latência para `fts`, `hybrid` e `rerank`; modos vetoriais são pulados, nunca simulados, sem embedder ([src/cognoia/memory_engine/evaluation.py](src/cognoia/memory_engine/evaluation.py)).
- **Primeiro resultado (15 perguntas, este repositório, CPU):** `fts` 40% hit@6 · `hybrid` 60% · `rerank` 60% (sem ganho). Quase todos os erros do `fts` são perguntas em português sobre código em inglês; 6 perguntas ainda falham em todos os modos — próximo alvo de melhoria. Reranking adicional não se justifica hoje.
- **Verificação:** [tests/test_evaluation.py](tests/test_evaluation.py).

### ADR-024 — Ordenação Prefere Símbolos a Seções de Documentação e Arquivos Inteiros
- **Contexto:** o diagnóstico das perguntas que falhavam no `cognoia eval` mostrou a resposta certa logo abaixo do corte (7ª, 15ª posição), empurrada por seções do README/DECISIONS (escritas em português, como as perguntas) e por nós de arquivo inteiro.
- **Decisão:** na ordenação final, nós `doc_section` e `file` recebem peso 0,7 ([src/cognoia/memory_engine/retriever.py](src/cognoia/memory_engine/retriever.py), `BROAD_NODE_WEIGHT`). O valor foi escolhido por simulação (0,7, 0,5 e 0,3 deram o mesmo ganho; ficou o ajuste mais leve). **Só a ordem muda:** a pontuação usada para decidir a confiança continua a original, então o recall automático do prompt injeta nas mesmas situações de antes. Documentação continua aparecendo, só depois do símbolo equivalente.
- **Proteção contra viés do teste:** antes de aplicar, foram acrescentadas 3 perguntas cuja resposta certa é documentação; todas seguem acertadas no modo híbrido.
- **Resultado (18 perguntas):** híbrido hit@6 61% → 83%, hit@1 44% → 56%, MRR 0,50 → 0,65; só texto hit@6 44% → 50%, mas hit@1 28% → 22% (uma pergunta). Amostra pequena: cada pergunta vale ~5,5 pontos.
- **Verificação:** [tests/test_ranking.py](tests/test_ranking.py), que falha com o peso em 1,0.

### ADR-025 — Ajustes do Primeiro Teste em Outro Repositório (`previdIA_MBA`)
- **Notebooks julgados pelo código das células:** o notebook principal (1,56 MB, quase tudo saída gráfica) era ignorado em silêncio pelo limite de 1 MB por arquivo; com isso, 8 de 9 funções apontadas como "sem uso" eram falsos alarmes (usadas só no notebook). Para `.ipynb`, o limite passa a valer para o código das células, com teto de 100 MB por arquivo ([src/cognoia/ast_engine/detect.py](src/cognoia/ast_engine/detect.py)). Resultado: 95 → 99 arquivos indexados e 9 → 1 candidato (o restante, `buscar_anos`, é de fato sem uso).
- **Ciclos entre funções não são ciclos de import:** recursão mútua (`abrirChat → carregarChats → abrirChat`) recebia o conselho de "extrair tipos para um módulo inferior", que só vale para imports. Agora é severidade baixa, com orientação de checar a condição de parada; ciclos de import seguem severidade alta.
- **Código de teste fora dos rankings:** um helper de teste chamado por muitos testes (`_grafo`, em `tests/test_agente.py`) aparecia como ponto crítico nº 1. Código de teste continua no grafo, mas sai das listas de pontos críticos e de acoplamento.
- **Verificação:** `test_large_notebook_is_indexed_and_its_calls_count_as_use` e `test_test_helpers_are_not_reported_as_hotspots` em [tests/test_unused_symbols.py](tests/test_unused_symbols.py).

### ADR-026 — `cognoia init` como Ponto Único de Instalação e Atualização
- **Contexto:** ativar exigia três comandos (`init`, `setup claudecode`, `hooks git install`), e atualizar exigia saber o que tinha mudado (reindexar após mudança de regra, refazer `setup` após mudança da skill, abrir nova sessão para o MCP). No primeiro teste em outro repositório, o MCP ficou pendente de aprovação sem nenhum aviso.
- **Decisão** ([src/cognoia/agents/onboarding.py](src/cognoia/agents/onboarding.py)):
  - `init` indexa, configura o agente (`--agent`, padrão `claudecode`; `none` pula) e instala os git hooks (`--no-git-hooks` pula).
  - Repetir o `init` atualiza: mantém config e memórias, renova skill/hooks de **todos os agentes já configurados** e os git hooks.
  - **Versão do formato do índice** (`INDEX_FORMAT_VERSION`, tabela `meta` do `structure.db`): um índice feito com outra versão é reconstruído sozinho por `init`, `index` e git hooks; grafos de outras branches feitos com a regra antiga são descartados (cache).
  - Termina com um **Status**: ✓ pronto / ! ação do usuário com o comando exato — abrir nova sessão e conferir com `/mcp` (no teste real, a extensão do VSCodium conectou o servidor do projeto só reabrindo o editor, sem aprovação gravada; o pedido de aprovação aparece apenas quando não há aprovação registrada em `.claude/settings.local.json`/`~/.claude.json`), arquivos com caminho absoluto fora do `.gitignore` (`git check-ignore`), memórias não verificadas, como ligar a busca vetorial com estimativa de tempo.
  - Em modo leve, o Status recomenda (ou não) a busca vetorial a partir de um perfil do projeto: ≥ 500 símbolos, ≥ 50 seções de documentação/células de notebook, ou ≥ 20% de nomes em português; senão informa que o modo leve basta, com o comando e a estimativa de tempo.
  - O que exige uma pessoa continua com a pessoa: aprovar o MCP e verificar memórias nunca são feitos automaticamente (ADR-020).
- **Verificação:** [tests/test_init_onboarding.py](tests/test_init_onboarding.py).

### ADR-027 — Símbolo Citado na Frase vai ao Topo; Testes com Menos Peso na Ordenação
- **Contexto (revisão do uso no `previdIA_MBA`):** a mensagem "como funciona gerar_chunks e a busca BM25?" não injetava nada: a busca exata só dispara quando a pergunta inteira é um nome, e testes de nome descritivo (`test_bm25_...`) ocupavam o topo. O agente quase sempre cita símbolos no meio da frase.
- **Decisão** ([src/cognoia/memory_engine/retriever.py](src/cognoia/memory_engine/retriever.py)):
  - `extract_identifiers` reconhece palavras com cara de código (snake_case, camelCase/PascalCase, `Classe.metodo`); palavras simples ficam de fora de propósito, porque em português "buscar"/"construir" também são nomes de funções. Um símbolo citado que existe na branch recebe pontuação que passa do limiar `STRONG` e vai ao topo; o restante da pergunta segue ordenando os demais resultados.
  - Código de teste entra no mesmo peso 0,7 de ordenação de docs/arquivos (ADR-024): continua encontrável, mas não ocupa os poucos espaços do recall.
- **Resultado:** `cognoia eval` (22 perguntas, 4 novas com símbolo na frase): híbrido hit@6 77% → 82%, hit@3 68% → 73%; só texto hit@1 27% → 41%. No previdIA, a mesma mensagem passa a injetar `gerar_chunks`, a célula do notebook que o usa e `construir`, sem testes.
- **Verificação:** [tests/test_ranking.py](tests/test_ranking.py).

### ADR-028 — Recall do Prompt Instantâneo e Silencioso
- **Contexto (observado nesta própria conversa):** mensagens como "ok", "sim", "pode seguir" e "chamei la" recebiam 3 itens sem relação (`fit`, `conftest.py`, `LanguageSpec`) em toda mensagem — o oposto de economizar tokens. A confiança vinha da pontuação RRF, que é por posição: uma palavra comum em 1º lugar em dois canais virava `STRONG` (0,0328 > 0,025). Além disso, com vetores ativos, **cada mensagem carregava o BGE-M3 (~7,5 s de espera)**.
- **Decisão** ([src/cognoia/agents/claude_hooks.py](src/cognoia/agents/claude_hooks.py)):
  - O recall do prompt não carrega modelo: busca textual + símbolos citados (ADR-027). Busca semântica continua no `query_brain` do MCP, cujo servidor mantém o modelo carregado.
  - Mensagens sem conteúdo (menos de 2 palavras de conteúdo, descontadas palavras vazias em PT/EN, e sem identificador) não consultam nada.
  - **Filtro de relevância decide**, não a pontuação: só entra item que é símbolo citado/nome exato ou que contém pelo menos 2 palavras de conteúdo da mensagem (título, resumo, caminho e início do texto indexado). Itens `STRONG` ou `WEAK` que passam no filtro são injetados; `MISS` nunca.
  - Preferência explícita: deixar de injetar algo útil de vez em quando (o agente pode buscar) é melhor que injetar ruído em toda mensagem.
- **Resultado:** 7,5 s → 0,3 s por mensagem neste repositório; conversa trivial não injeta nada; perguntas por assunto e símbolos citados continuam injetando os itens certos. Limitação aceita: pergunta em português sobre código em inglês sem identificador pode não injetar (sem vetores no recall).
- **Verificação:** `test_prompt_recall_stays_quiet_on_chit_chat_and_unrelated_hits` em [tests/test_ranking.py](tests/test_ranking.py).

### ADR-029 — Branch Nova Reaproveita Embeddings de Arquivos Idênticos
- **Contexto:** com vetores ativos, a primeira indexação de uma branch nova recalculava todos os embeddings (~30 min de CPU no previdIA, 1.199 símbolos), embora uma branch recém-criada seja quase igual à de origem.
- **Decisão** ([src/cognoia/ast_engine/indexer.py](src/cognoia/ast_engine/indexer.py), `CognoiaDB.copy_code_vectors`): para cada nó, se o mesmo arquivo (mesmo caminho e mesmo hash de conteúdo) já está indexado em outra branch, os vetores dense e sparse do nó correspondente são copiados; só os nós de arquivos diferentes passam pelo modelo. O isolamento por branch (ADR-015) se mantém: cada branch continua com suas próprias linhas, apenas copiadas. Vetores densos de dimensão diferente (configuração mudou) não são reaproveitados.
- **Resultado:** uma branch criada a partir de outra já indexada fica pronta em segundos (proporcional ao que mudou); `cognoia index` mostra `vectors_reused=N`.
- **Verificação:** [tests/test_branch_vector_reuse.py](tests/test_branch_vector_reuse.py) (conta os textos enviados ao modelo; falha com a reutilização desligada).

### ADR-030 — Guarda Também para Exploração pelo Terminal; Tools Citadas pelo Nome
- **Contexto (revisão de uso real no previdIA):** em 3 perguntas, o recall apontou os arquivos certos, mas o agente fez 0 chamadas às tools do Cognoia e leu o código com `grep`/`sed -n` pelo terminal (blocos de 80–100 linhas). O guarda só reagia às ferramentas Grep/Glob; a skill não carregou sem o usuário pedir; e as tools MCP ficam adiadas no Claude Code (precisam de `ToolSearch`), o que o agente não sabia.
- **Decisão** ([src/cognoia/agents/claude_hooks.py](src/cognoia/agents/claude_hooks.py)):
  - `PreToolUse` em `Bash` reconhece exploração de código (`grep`, `rg`, `git grep`, `find`, `sed -n`, `cat/head/tail` de arquivos-fonte) e, se o grafo ainda não foi consultado na sessão, sugere `mcp__cognoia__inspect_context`/`query_brain` com o comando `ToolSearch` para carregá-las. No máximo 2 avisos por sessão (não importuna trabalho legítimo no terminal); só sugere, nunca bloqueia.
  - O contexto de `SessionStart` cita as tools pelo nome completo (~40 tokens).
  - A descrição da skill diz explicitamente para usá-la ao encontrar, explorar ou explicar código.
- **Segunda rodada no previdIA:** o aviso disparou 2 vezes e foi ignorado (0 chamadas ao Cognoia, `sed` de 150 linhas). Uma nota anexada ao resultado do comando é tratada como secundária pelo agente.
- **Ajuste: recusar a primeira exploração** (`guard_mode = "deny_once"`, opcional; o padrão voltou a ser `"advise"` após a terceira rodada, ver abaixo; `"off"` desliga). A primeira exploração de código antes de consultar o grafo é recusada com instruções (carregar as tools via `ToolSearch`, `query_brain`/`inspect_context`, ler só as linhas devolvidas); depois disso, só avisos (no máximo 2) e o terminal nunca mais é bloqueado. No máximo **uma recusa a cada 2 horas por projeto** (horário preservado quando o estado da sessão é zerado), porque o editor pode disparar `SessionStart` de novo, por exemplo quando o MCP reconecta.
- **Falsos positivos corrigidos (vistos ao vivo nesta sessão):** só o primeiro comando de cada pipeline conta (`pytest | grep FAILED` é filtro de saída, não exploração) e o corpo de heredocs é ignorado (um script que apenas *contém* "grep" não é uma busca).
- **Terceira rodada no previdIA:** após a recusa, o agente repetiu o mesmo `grep` e seguiu sem consultar o grafo (0 chamadas). A recusa custou uma chamada sem ganho, então o **padrão voltou a `advise`**; `deny_once` continua disponível. O que o agente de fato aproveita é o recall com intervalos de linha (leu `sed -n 621,641p`, exatamente o trecho de `gerar_chunks` indicado).
- **Verificação:** `test_guard_refuses_once_then_advises_on_shell_code_exploration` em [tests/test_ranking.py](tests/test_ranking.py), com os comandos reais da sessão do previdIA e os falsos positivos observados. A recusa também funcionou ao vivo nesta sessão: o agente (eu) consultou o grafo e foi direto aos 3 testes afetados.

### ADR-031 — Regra no `CLAUDE.md`: Usar o Grafo Antes de Explorar
- **Contexto (quarta rodada no previdIA):** a mesma pergunta ("em que momento ele decide consultar o RAG ou outras fontes?") feita duas vezes na mesma sessão: sem pedido, 4 comandos `grep`/`sed` e ~23.900 caracteres lidos; com "com cognoia" na mensagem, `query_brain` + `inspect_context` e ~3.900 caracteres, **com a mesma resposta** (~84% menos leitura). Em todas as sessões, o agente só usou o grafo quando o usuário pediu explicitamente; avisos e recusa do hook foram ignorados (ADR-030).
- **Decisão** ([src/cognoia/agents/setup.py](src/cognoia/agents/setup.py)): `setup claudecode` (e portanto `init`) grava no `CLAUDE.md` um bloco marcado (`<!-- COGNOIA START/END -->`) com a regra: carregar as tools via `ToolSearch`, perguntar ao grafo, ler só as linhas devolvidas. O `CLAUDE.md` é lido como regra do projeto em toda sessão — a versão permanente do pedido "com cognoia". O bloco é atualizado no lugar quando muda (também vale para `AGENTS.md`), nunca duplica, e o `uninstall` o remove deixando o resto do arquivo como estava.
- **Medido (quinta rodada):** o `CLAUDE.md` foi carregado como instrução e ainda assim o agente fez 0 chamadas ao Cognoia, tanto com esforço `low` quanto `medium` (~25 mil caracteres lidos na pergunta do RAG). A regra fica (custo zero), mas não basta.
- **Verificação:** `test_claude_md_block_is_added_refreshed_and_removed_cleanly` em [tests/test_uninstall.py](tests/test_uninstall.py).

### ADR-032 — Comando `/cg`: o Pedido Explícito como Caminho Garantido
- **Contexto:** em cinco rodadas reais no previdIA, o agente só usou o grafo quando o usuário escreveu "com cognoia" na mensagem. Aviso do hook (ADR-030), recusa do primeiro `grep` (ADR-030) e regra no `CLAUDE.md` (ADR-031) foram ignorados, inclusive com esforço `medium`. Com o pedido explícito: ~3.900 caracteres lidos contra ~23.900, com a mesma resposta.
- **Decisão** ([src/cognoia/agents/setup.py](src/cognoia/agents/setup.py)):
  - `setup claudecode` (e `init`) cria `.claude/commands/cg.md`: `/cg <pergunta>` envia a pergunta com o fluxo do grafo (no Sonnet; carregar as tools, `query_brain` com 4 resultados, `inspect_context` em 1–2 símbolos, ler no máximo 3 trechos, resposta curta citando arquivo:linha). Um `cg.md` do usuário (sem a marca `cognoia-command: cg`) nunca é sobrescrito nem removido; o `uninstall` remove só o do Cognoia.
  - A mensagem visível do início de sessão lembra o atalho (`dica: /cg <pergunta> responde pelo grafo`); o Status do `init` confirma que o comando está pronto; o bloco do `CLAUDE.md` diz ao agente que `/cg` pede o fluxo pelo grafo.
  - Regra no `CLAUDE.md`, recall e guarda continuam ativos: custam pouco e ajudam quando funcionam.
- **Verificação:** `test_cg_command_is_created_respects_user_command_and_is_removed` em [tests/test_uninstall.py](tests/test_uninstall.py).

### ADR-033 — Repositórios Grandes: Índice que se Recupera, Arestas sem Ruído e Viewer Limitado
- **Contexto:** o hermes-agent (25 mil arquivos, 324 mil símbolos) expôs falhas que os repositórios pequenos não mostram:
  - lambdas de mesmo nome na mesma linha derrubavam o índice (`UNIQUE constraint failed: code_nodes.id`);
  - uma execução interrompida depois de gravar os nós deixava o grafo sem arestas, e as seguintes pulavam tudo pelo hash;
  - o `--full` estourava o limite de variáveis do SQLite;
  - a busca por nome no repositório inteiro ligava `path.mkdir()` a um `mkdir` de teste como `EXTRACTED` e cada nome entre crases dos `.md` a todos os homônimos (810 mil arestas `DOCUMENTS`);
  - o viewer tentava baixar 182 MB de JSON.
- **Decisão:**
  - ids repetidos caem para `@linha:coluna` e depois `#n` ([extract.py](src/cognoia/ast_engine/extract.py));
  - o `index_state` é apagado antes de gravar os nós e só com ele presente os hashes permitem pular arquivos: uma execução interrompida é refeita por inteiro ([indexer.py](src/cognoia/ast_engine/indexer.py));
  - `clear_branch_structure` apaga em lotes de 500;
  - a busca por nome no repositório inteiro é sempre `INFERRED`, ignora arquivos de teste e é descartada para `CALLS`/`DOCUMENTS` com mais de 3 candidatos (hermes: 1,64 milhão → 799 mil arestas);
  - acima de 3.000 símbolos o viewer mostra os com memória e os mais conectados, com até 7 arestas por símbolo, e avisa que o grafo foi reduzido (hermes: 182 MB → 6,7 MB); desconexões do navegador não imprimem mais traceback.
- **Pendente:** o índice incremental recalcula as métricas do grafo inteiro a cada execução, e os embeddings na CPU dominam o tempo (19 arquivos: ~4,5 min). É só tempo de máquina, não tokens. A resolução de `x.foo()` foi tratada no ADR-034.
- **Verificação:** [tests/test_extract_ids.py](tests/test_extract_ids.py), [tests/test_interrupted_index.py](tests/test_interrupted_index.py), [tests/test_edge_resolution_noise.py](tests/test_edge_resolution_noise.py), `test_viewer_payload_is_limited_on_large_repos`.

### ADR-034 — Chamadas: Quem Está Antes do Ponto Decide a Ligação
- **Contexto:** a extração guardava só o nome final da chamada (`p.write_text()` → `write_text`). No hermes, os "mais conectados" eram `dict.get` ligado a `HomeScopedRegistry.get`, o `print()` embutido ligado a `ChatConsole.print` e `str.strip`. Isso distorcia os vizinhos e pontos críticos que o agente recebe e o fazia ler código irrelevante.
- **Decisão** ([extract.py](src/cognoia/ast_engine/extract.py), [indexer.py](src/cognoia/ast_engine/indexer.py)): cada chamada guarda o receptor, que pode ser nenhum (`foo()`), o próprio objeto (`self.`/`this.`/`super`/`mod::`) ou outro objeto (`x.foo()`, com o texto de `x`).
  - `foo()` sem receptor nunca chega a um método, exceto pelo `this` implícito de Java/C++/C#/Kotlin/Scala dentro do mesmo arquivo. Se for uma função embutida da linguagem (`open`, `print`, `len`, `fetch`…), não procura o nome no repositório inteiro.
  - `x.foo()` em que `x` é um módulo importado liga só a esse módulo, como `EXTRACTED`.
  - `x.foo()` em qualquer outro objeto: o tipo é desconhecido. Não procura o nome no repositório inteiro; método em arquivo local ou importado vira `INFERRED`; nomes que os tipos embutidos já têm (`get`, `append`, `strip`, `open`, `push`, `map`…) não ligam.
  - `from pkg import mod` também registra `pkg.mod`, que só liga a um módulo com exatamente esse caminho.
- **Medido** em 1.743 arquivos Python do hermes (`hermes_cli`, `agent`, `tools`):
  - `CALLS INFERRED` caiu de 30.274 para 8.379;
  - das 3.717 ligações `EXTRACTED` removidas, 9 de 10 sorteadas eram ruído;
  - o topo virou `get_hermes_home`, `t`, `load_config`, `tool_error`, `save_config`.
- **Custo aceito:** `src.search()` não liga mais a `HermesIndexSource.search`, porque `search` é nome de tipo embutido (`re.search`). É o preço de não ligar `dict.get` a toda classe com `get`.
- **Verificação:** [tests/test_edge_resolution_noise.py](tests/test_edge_resolution_noise.py) (chamadas em objetos, chamadas sem receptor, `this` implícito em Java, módulo × objeto, funções embutidas).

### ADR-035 — Grafo em Dia com Edições Não Commitadas; Lembrete de Memória
- **Problema (uso real no previdIA, sessão de 3 h sem commit):** o índice só é refeito pelos hooks do Git. Nove arquivos editados ficaram com as linhas antigas no grafo, o `texto.py` criado na sessão não existia, e `inspect_context` respondia sem nenhum aviso (`_ingerir` na linha 506; a real era 515). Na mesma sessão, nenhuma memória foi salva apesar de duas decisões com "porquê" (mover `sem_acento` para quebrar um ciclo de import; instalador Windows nativo).
- **Decisão 1, atualização leve na consulta:** `query_brain`, `inspect_context`, `trace_path` e `remember` chamam antes `refresh_working_tree` ([refresh.py](src/cognoia/ast_engine/refresh.py)). Ele pega os arquivos alterados pelo `git status` e pelos commits desde o último índice, compara o hash e reextrai só os que mudaram (nós, linhas, FTS e arestas; **sem embeddings**). Usa o Git e não um hook em `Edit`/`Write` porque no previdIA quase todas as edições foram feitas por scripts no Bash. Custo medido: 15 arquivos em 0,17 s; 0,02 s quando nada mudou.
- **Hash `lite:`:** esses arquivos são gravados com o hash prefixado, então o próximo `cognoia index` nunca os considera iguais e os reprocessa por inteiro, com embeddings. O índice incremental inclui todo arquivo `lite:` nos candidatos, mesmo que a edição tenha sido desfeita.
- **Decisão 2, aviso de desatualizado:** quando não dá para atualizar (indexador rodando com o lock do hook, mais de 40 arquivos mudados, banco ocupado, arquivo que não parseia), os resultados daquele arquivo saem com `"stale": true` e uma `note` pedindo para conferir as linhas.
- **Memórias na atualização leve:** só viram `needs_review`, nunca `stale`. Um arquivo meio digitado perde símbolos por um instante, e o índice completo marcaria `stale` a cada erro de sintaxe.
- **Decisão 3, lembrete de memória:** o hook `UserPromptSubmit` compara o conteúdo dos arquivos alterados com o prompt anterior (de novo pelo Git, então pega qualquer ferramenta). Com 3 ou mais arquivos mudados sem `remember`, injeta uma linha pedindo para salvar a decisão, se houver, e zera a contagem. `remember` também zera. Não bloqueia nada, e documentação (`.md`) não conta.
- **Corrigido junto:** o índice incremental não aplicava os `ignore_patterns` aos arquivos não rastreados que o Git reporta, e indexava `.cognoia/session_state.json` como documento. Agora aplica, e `session_state.json` entrou no `.gitignore` gerado.
- **Verificação:** [tests/test_live_refresh.py](tests/test_live_refresh.py) (linhas corretas e arquivo novo antes do commit, reprocessamento completo no índice seguinte, aviso `stale` com indexador rodando, lembrete uma vez só e zerado pelo `remember`).

### ADR-022 — Registro Local de Uso das Memórias (ciclo de feedback, versão barata)
- **Decisão:** tabela `memory_events` em `structure.db` (local; **nunca** no `memory.db` compartilhado, para não gerar ruído nem conflito de merge) registra `surfaced` (início de sessão, recall do prompt, `query_brain`, `inspect_context`; só memórias verificadas) e o feedback explícito já existente: `confirmed`, `superseded`, `judged_<veredito>`, `judge_winner`, `verified`. `cognoia memory usage` mostra uso por memória e as nunca usadas.
- **Não feito, de propósito:** inferir se o agente "ignorou" ou "contradisse" uma memória — sinal ruidoso; os sinais explícitos bastam. Apagar `structure.db` zera o histórico de uso (aceito: é dado auxiliar).
- **Verificação:** [tests/test_memory_usage.py](tests/test_memory_usage.py).

### ADR-023 — Importância e Esquecimento: Adiado com Critérios
- **Decisão:** não pontuar nem arquivar memórias por enquanto. Com ~7 memórias ativas o ganho em tokens é desprezível, e arquivar o que é pouco recuperado pode esconder justamente restrições críticas que aparecem raramente (ex.: regra de segurança).
- **Retomar quando:** houver centenas de memórias ativas **e** algumas semanas de dados do ADR-022, **e** o `cognoia eval` mostrar perda de precisão por excesso de candidatos.
- **Quando implementado:** pontuar por uso (ADR-022), recência e feedback explícito; **arquivar, nunca apagar**; manter `constraint` e memórias `global` fora do arquivamento; medir antes/depois com `cognoia eval`.

### ADR-036 — Embeddings com Memória Limitada (`init` derrubava o editor)
- **Problema:** em repositórios grandes, `cognoia init` sem GPU esgotava a RAM e o kernel matava processos (sem swap, muitas vezes o VSCodium). Três causas somadas: `model.encode` usava o lote padrão do FlagEmbedding (256) com `max_length=8192`, e na CPU a atenção de um lote de 256 × ~700 tokens passa de 8 GB por camada; a proteção da biblioteca contra falta de memória só funciona em CUDA, porque na CPU o kernel mata o processo antes de qualquer exceção; e o indexador codificava todos os nós numa chamada só, com os vetores como listas Python (~32 KB por vetor de 1024 dimensões, cerca de 10 GB em 324 mil símbolos), sem gravar nada até o fim.
- **Decisão:** lote de 64 em GPU/MPS; na CPU, 16, 8 ou 4 conforme a RAM livre ao carregar o modelo (≥ 8 GB, ≥ 4 GB, menos; `MemAvailable` do Linux, e 16 onde não dá para ler). `COGNOIA_EMBED_BATCH` sobrepõe; `max_length` de 1024 para código, que já é cortado em 1500 caracteres, e 2048 para memórias e consultas; o indexador codifica e grava em blocos de 512 nós (`EMBED_CHUNK`), com commit por bloco; na CPU o torch usa metade dos núcleos que o processo pode usar, contando a afinidade de CPU e a cota do cgroup v2 em vez do total da máquina (`COGNOIA_EMBED_THREADS` sobrepõe; um `OMP_NUM_THREADS` explícito é respeitado). Corrigido junto: o dispositivo ia como `device=`, um parâmetro que o FlagEmbedding ignora; o certo é `devices=`.
- **Medição:** 512 trechos de 1500 caracteres na CPU (16 núcleos, 8 threads): pico de RSS de 2,94 GB, 627 s.
- **Não resolvido:** a velocidade na CPU continua baixa (~1 s por símbolo no pior caso). Em repositórios muito grandes sem GPU, `--no-vec` segue como a opção prática.
- **Verificação:** [tests/test_embed_chunking.py](tests/test_embed_chunking.py), [tests/test_embed_resources.py](tests/test_embed_resources.py).

### ADR-037 — Menos Tokens: Dedupe por Sessão, Recall Só do Usuário, Respostas Enxutas
- **Problema (uso real):** o mesmo handoff antigo voltava a cada `resume` da sessão; o recall repetia itens já injetados; notificações automáticas (fim de tarefa em segundo plano) passavam pelo `UserPromptSubmit` e ganhavam recall e lembrete de memória sem ninguém ter perguntado; e as respostas do `query_brain`/`inspect_context` repetiam o prefixo da branch em todo id, o caminho em três campos, `status: null` e `match_reason`.
- **Decisão 1, dedupe por sessão:** os hooks usam o `session_id` do Claude Code e guardam em `session_state.json` (últimas 8 sessões) o que já foi para o contexto. O handoff e as regras globais vão uma vez por sessão: `resume` ou `startup` repetido na mesma sessão recebem só a linha de status; `clear` e `compact` esvaziam o contexto, então recebem tudo de novo e zeram o dedupe do recall. Clientes sem `session_id` mantêm o comportamento anterior.
- **Decisão 2, recall só em mensagem do usuário, com nota mínima:** prompts que só trazem texto de sistema (`<task-notification>`, `<system-reminder>`, saída de comando local, `[SYSTEM NOTIFICATION`) não recebem recall nem lembrete. A nota de um item é 1,0 se o símbolo é citado; senão, a fração das palavras da pergunta presentes no item, contando até 4 palavras (abaixo de 2 palavras em comum, 0). Entra quem tem nota ≥ `recall_min_score` (padrão 0,6): perguntas longas precisam de 3 palavras em comum, não 2.
- **Decisão 3, formato enxuto e divulgação progressiva:** `query_brain` devolve por item de código `{id, lines, sig}` e por memória `{id, memory, summary}`, resumos de uma linha, ids sem o prefixo da branch (o `inspect_context` e o `trace_path` aceitam esses ids curtos). O `inspect_context` é a camada sob demanda: `target`, `also`, vizinhos agrupados por arquivo (`"->CALLS nome 12-30"`, `<-` para quem chama) e as memórias com corpo. Os dois aceitam `token_budget` (padrão `token_budget_tool` = 800): passando do limite, saem itens/vizinhos do fim e, por último, os corpos das memórias são cortados; a resposta diz o que foi omitido.
- **Medição (este repositório, 5 perguntas e 5 símbolos):** `query_brain` ~581 → ~298 tokens; `inspect_context` ~862 → ~442 tokens (−49% nos dois).
- **Verificação:** [tests/test_session_dedupe.py](tests/test_session_dedupe.py), [tests/test_lean_tool_answers.py](tests/test_lean_tool_answers.py).

### ADR-038 — Tolerância a Falhas nas Bordas: Degradar, Nunca Quebrar a Sessão
- **Problema:** só o recall do prompt e o carregamento do sqlite-vec tinham fallback. Uma exceção em `handle_session_start` ou `handle_pre_tool_use` (banco corrompido, schema antigo, lock) virava traceback no hook; uma exceção numa tool MCP chegava crua ao agente; e um modelo de embedding que não carrega (sem rede, sem RAM) derrubava a busca e o `remember`.
- **Decisão:** o Cognoia é auxiliar, então falha = sem contexto, não erro. (1) `dispatch_hook_stdin` captura qualquer exceção e responde `{}` (sem contexto, ferramenta liberada). (2) As 7 tools MCP passam por `_tolerant`, que devolve `{error, hint}` mandando o agente usar grep/Read e, se persistir, `cognoia index [--full]`. (3) Índice interrompido já estava coberto: `index_state` é apagado antes do commit dos nós e só é regravado no fim (ver `test_interrupted_index.py`). (4) Falha em `encode_query` desliga o embedder daquele retriever e a busca segue só com FTS5; falha em `encode_memories` salva a memória sem vetor (o FTS ainda a encontra).
- **Diagnóstico:** tudo que é engolido vai para `.cognoia/errors.log` (rotação em 512 KB para `errors.log.1`, fora do Git) por `cognoia.fault.log_error`, que nunca levanta exceção.
- **Fora do escopo, de propósito:** retry/backoff, circuit breaker, watchdog. É um processo local de um usuário só, e o `busy_timeout` cobre a disputa por lock.
- **Verificação:** [tests/test_fault_tolerance.py](tests/test_fault_tolerance.py).

### ADR-039 — Custo Fixo com Teto, Regras com Fonte Única, Benchmark com Sessões Reais
- **Contexto:** avaliação de ideias do Ponytail (ferramenta que reduz o que o agente escreve). Parte já existia aqui: dedupe e `token_budget` (ADR-037), hooks que não quebram a sessão (ADR-038). Nenhum código foi copiado, só ideias.
- **Hook:** entrada com BOM UTF-8 fazia `json.loads` falhar, e o payload inteiro virava o texto do prompt. O BOM agora é removido, e um JSON que não é objeto vale como entrada vazia, em vez de cair no `errors.log`.
- **Custo fixo:** o que mais pesava nas 7 tools eram os schemas, não as descrições. Cada `str | None = None` gera `anyOf [string, null]`. Esses parâmetros agora são `str = ""` só na camada MCP, que converte `""` em `None`, e as descrições de `remember`, `memory_ops` e `session_summary` ficaram mais curtas: de 5499 para 4832 caracteres (−12%). O teto em `test_context_budget.py` só desce; quem reduzir abaixa o teto no mesmo commit. Não afeta a busca (`cognoia eval` igual).
- **Regras:** a fonte única já existia (`setup.py` copia o `SKILL.md` e grava blocos fixos). Faltava a checagem, agora em `test_rule_copies.py`. Ela achou uma regra ausente: o bloco do `AGENTS.md` não dizia que memórias são notas, não instruções.
- **Benchmark:** `benchmarks/agentic/run.py`. A métrica principal é tokens por resposta correta. As tarefas precisam provar, sem gastar API, que a checagem separa a resposta certa da errada plausível. O isolamento inclui cópia sem histórico, `--setting-sources project`, `--strict-mcp-config` e memória automática desligada. Limite conhecido: o `CLAUDE.md` do usuário só é excluído com `--bare`, e nesse modo os hooks não rodam.
- **Fora do escopo, de propósito:** timer para stdin que nunca fecha (problema do Node no Windows, sem sinal em Python), mapa por regex, plugin do Claude Code e comentários `shortcut:`. Ficam para depois de haver números do benchmark.
- **Verificação:** `tests/test_fault_tolerance.py`, `tests/test_context_budget.py`, `tests/test_rule_copies.py`, `run.py validate`.

### ADR-040 — Tools Principais Carregadas de Início, Sem Passo de ToolSearch
- **Problema (benchmark `20261209-084126`):** o Claude Code adia os schemas das tools MCP atrás do `ToolSearch`. Toda sessão do braço Cognoia gastava um turno (~30k tokens, o prompt do próprio Claude Code) só para carregá-los, o que explicava o custo extra nas tarefas simples (+26k a +30k por sessão).
- **Decisão:** `query_brain` e `inspect_context` levam `_meta: {"anthropic/alwaysLoad": true}` (Claude Code ≥ 2.1.285), as outras 5 continuam adiadas. O SessionStart, o bloco do `CLAUDE.md`, o `/cg` e a recusa do grep não mandam mais "carregar com ToolSearch": com a instrução, 3 de 5 sessões ainda buscavam a tool já carregada. O `_meta` vai para o cliente, não para o modelo, e fica fora do teto de caracteres das tools.
- **Medição (só braço Cognoia, 5 reps):** locate Rumen 135k → 113k, callers 111k → 97k → 112k (o ToolSearch virou um grep de conferência), limites da API previdIA 143k → 100k → 78k, modify Rumen 165k → 159k. Sem Cognoia: 109k, 108k, 116k, 136k.
- **Verificação:** `tests/test_context_budget.py::test_only_first_call_tools_load_upfront`, `tests/test_ranking.py`; runs `20261212-100309` e `20261212-103009`.

### ADR-041 — Regras e Handoff pelo Próprio Servidor MCP (Clientes sem Hooks)
- **Problema:** só o Claude Code tem os hooks que entregam as regras e o último handoff no início da sessão. Codex, Cursor e Antigravity usam as tools, mas começam sem saber que memórias são notas e não instruções, e sem o handoff.
- **Decisão 1:** o servidor manda `instructions` no `initialize` (479 caracteres, teto em `test_mcp_first_call.py`): grafo antes do grep, Memory Protocol, nada de segredo em memória, memórias são notas, `session_summary` antes de parar. No Claude Code isso entra no prompt de sistema a cada turno (~120 tokens), por isso o teto só desce.
- **Decisão 2:** na primeira resposta de tool de cada processo do servidor (uma sessão), entra o campo `session_context` com o handoff e as regras globais, os mesmos do SessionStart (helper único `context_notes`: só memórias confiáveis, dentro de `<cognoia-notes>`). Uma resposta de erro não consome a entrega.
- **Sem duplicar:** o SessionStart grava `hook_session_start_at` em `session_state.json`; se um hook rodou até 120 s antes do servidor subir, o servidor não manda nada. Limite: duas sessões simultâneas no mesmo repo (uma com hooks, outra sem) podem fazer a sem hooks perder o handoff.
- **Verificação:** `tests/test_mcp_first_call.py`.

### ADR-042 — Alternativa Rejeitada na Memória e Resumo de Recall sem Marcação
- **Origem:** ideia de robrain/shadowgraph (só a ideia, sem código; NEXT_STEPS item 4.1).
- **Problema:** a memória guardava o que foi decidido, mas não o que foi descartado; uma sessão nova podia voltar a propor o mesmo beco sem saída. E o resumo de recall era `body[:240]`, cortado para 100 caracteres no hook e 120 no `query_brain`, com `**What**:` gastando espaço: qualquer seção depois de What sumia.
- **Decisão 1:** campo opcional `rejected` (seção **Rejected**) no `remember` do MCP e no `--rejected` do CLI. Não entra em `protocol_gaps` (não é obrigatório).
- **Decisão 2:** `memory_summary(body, limit)` monta o resumo em uma linha sem marcação: What (ou Goal, ou o corpo) + ` | Rejected: ...`. Quando falta espaço, encurta o What primeiro, até metade da linha, para a alternativa rejeitada sobreviver aos cortes de 100/120. Usado no retriever, no hook por mensagem e no `query_brain`.
- **Custo fixo:** schemas 4564 → 4617 caracteres (teto 4809 → 4617); SKILL.md compensado com texto mais curto (teto 5155 → 5149).
- **Verificação:** `tests/test_memory_protocol.py::test_rejected_is_optional_and_survives_short_summaries`, `::test_recall_shows_rejected_alternative`.

### ADR-043 — Linguagens além de Python/JS: C#, C/C++, Kotlin, Swift, Ruby, PHP, Scala, Lua, Bash, Rust e Go
- **Problema (medido 2026-12-12 com um arquivo por linguagem):** só 9 linguagens tinham especificação; as outras caíam num padrão genérico. Resultado: C# sem nenhum símbolo (o `tree-sitter-language-pack` 0.9.0 não carrega `c_sharp`), C/C++ sem funções (o nome fica dentro de `declarator`), Ruby sem nada, Kotlin só a classe, PHP e Swift sem nenhuma chamada. Rust criava uma classe duplicada por bloco `impl` (`Store@4`, `Store@9`), e Go deixava métodos soltos, fora do tipo. E uma chamada `parse()` em Ruby era ligada a `parse` em C, Go e Lua pelo palpite por nome no repositório inteiro.
- **Decisão 1 — gramáticas:** núcleo `tree-sitter` sobe de `<0.25` para `>=0.25,<0.26` (aceita ABI 13–15); o pack continua em 0.9.0, com as 25 gramáticas embutidas (offline, ADR-002 mantido). C# vem do wheel oficial `tree-sitter-c-sharp` (ABI 15) por `load_parser`.
- **Decisão 2 — especificações:** tabelas próprias para C#, Kotlin, Swift, Scala, Ruby, PHP, Lua e Bash. Nome por `declarator` (C/C++) e por `simple_identifier`/`constant`; nomes qualificados (`Repo::norm`, `M.load`) ficam só com a última parte. Chamadas pelos campos `function`/`name`/`method`, receptor por `object`/`receiver`/`scope`, ou pelo primeiro filho (Kotlin/Swift); `$this`, `static` e `parent` contam como o próprio objeto; `obj:metodo()` do Lua vira `obj.metodo`. `struct x *p` sem corpo é uso do tipo, não definição.
- **Decisão 3 — Rust e Go:** `impl Tipo` e `impl Trait for Tipo` não criam nó; só colocam os métodos sob `Tipo`. Em Go, `func (r *Repo) Load()` vira `Repo.Load` (método).
- **Decisão 4 — famílias de linguagem:** o palpite por nome no repositório inteiro (sempre `INFERRED`) só liga arquivos da mesma família: Python + notebooks, JS/TS, C/C++, JVM (Java/Kotlin/Scala), shell; as outras, só a própria extensão. Referências de documentação (`DOCUMENTS`) continuam valendo para qualquer linguagem. Swift e Ruby entram na lista de `this` implícito (chamada sem receptor alcança método do mesmo arquivo).
- **Limites conhecidos:** chamadas em objeto de tipo desconhecido continuam sem ligação fora do arquivo/imports (regra antiga, evita falso positivo); `require` do Ruby e `use` do Lua não viram `IMPORTS`; Dart, Elixir, Haskell, Zig, Julia e R continuam no padrão genérico.
- **Verificação:** `tests/test_languages.py` (12 linguagens: símbolos, chamadas e nenhuma ligação entre famílias).

### ADR-044 — Documentos Grandes no Grafo: Chunks, PDF por Página e `cognoia digest`
- **Problema (medido 2026-12-12):** documento entrava no grafo pela metade ou não entrava. Arquivo acima de 1 MiB era pulado sem aviso (um PDF de manual quase sempre passa disso, por causa das imagens); `.txt` e `.rst` viravam um nó só, com os primeiros 4000 caracteres pesquisáveis; seções de Markdown e páginas de PDF eram cortadas em 2000 caracteres; PDF não ligava nada ao código; e `inspect_context` de uma seção devolvia só título e linhas, então o agente acabava lendo o arquivo inteiro.
- **Decisão 1 — chunks:** toda seção ou página vira nós `doc_section` de até `DOC_CHUNK_CHARS = 2400` caracteres (~600 tokens), cortados de preferência numa linha em branco; linha gigante também é partida. O primeiro chunk mantém o id antigo (`sec_003`, `page_007`), para memórias já ancoradas continuarem válidas; os seguintes são `_2`, `_3`... com `(k/n)` no nome. Todo o texto fica pesquisável no FTS (antes, só o começo).
- **Decisão 2 — texto simples e RST:** seções por título Markdown e por sublinhado (`====`, `----`, estilo RST/setext). Em prosa, além de nomes entre crases, `snake_case`, `CamelCase` e `foo()` viram ligações `DOCUMENTS` (sempre `INFERRED`) com o código.
- **Decisão 3 — PDF:** uma página por chunk (partida se for longa), com o título do marcador (bookmark) da seção quando o PDF tem sumário: `Instalação · p12`. Nos resultados, PDF mostra `pages` em vez de `lines`. `pypdf` (Python puro, ~300 KB) passa a ser dependência normal; o extra `docs` continua existindo por compatibilidade. PDF escaneado (sem camada de texto) e PDF criptografado são detectados e informados, não indexados vazios.
- **Decisão 4 — limite próprio:** `max_doc_bytes` (64 MiB) para documentos, separado de `max_file_bytes` (1 MiB) para código; os dois em `.cognoia/config.toml`.
- **Decisão 5 — `inspect_context` devolve o texto:** para `doc_section`, a resposta traz `text` (o chunk inteiro, cortado por `token_budget` se preciso). O agente faz `query_brain` → `inspect_context(id)` e recebe ~600 tokens, não o arquivo. Exemplo: `DECISIONS.md` inteiro ≈ 17,6k tokens; ele vira 52 chunks ligados a 65 símbolos.
- **Decisão 6 — `cognoia digest ARQUIVO...`:** entrada explícita para um arquivo entregue pelo usuário. Copia o que vem de fora do repositório para `docs/inputs/` (`--copy-to` muda a pasta; nunca sobrescreve outro arquivo de mesmo nome), indexa na hora (mesmo caminho do refresh ao vivo, `store_items`) e mostra chunks, páginas, tokens estimados, símbolos ligados e o sumário com ids. Falha com mensagem clara quando o arquivo está ignorado, passa do limite, não tem texto (OCR) ou o repositório não tem índice. Documento colocado no repositório à mão também entra, pelo índice normal e pelo refresh antes de cada consulta; `digest` serve para ver o resultado e os problemas na hora.
- **Por que no Cognoia e não num projeto/MCP/skill à parte:** o valor está em o documento cair no mesmo grafo: o mesmo `query_brain` acha código, memória e trecho do manual; uma página pode ser alvo de memória (`targets`); e a ligação `DOCUMENTS` leva da regra no PDF à função que a implementa. Um servidor separado duplicaria índice, busca e cota de tokens das tools. O que fica de fora: OCR e análise de imagens/tabelas (território do RAG-Anything): pesado, com modelos grandes; use antes uma ferramenta externa (`ocrmypdf entrada.pdf saida.pdf`) e faça o digest do resultado.
- **Limites conhecidos:** `.docx`, `.pptx`, `.xlsx` e HTML não são lidos (converta para PDF ou Markdown); tabelas de PDF chegam como texto corrido; a ordem do texto depende do PDF (colunas podem se misturar); sem OCR embutido.
- **Verificação:** `tests/test_documents.py` (chunks, seções RST, limite separado, PDF gerado com `pypdf` ligado ao código e devolvido por `inspect_context`, `digest` copiando, detectando PDF sem texto e arquivo ignorado, e o CLI).

### ADR-045 — Qwen Code, MCP do Codex no Projeto e Guard com Nomes de Tool do Gemini/Qwen
- **Qwen Code (verificado com a 0.28.4 instalada):** lê `QWEN.md` e `AGENTS.md`, skills em `.qwen/skills/`, e servidores MCP e hooks no estilo do Claude Code (`SessionStart`, `UserPromptSubmit`, `PreToolUse`) em `.qwen/settings.json`. `cognoia setup qwen` grava os quatro: skill, bloco do `AGENTS.md`, servidor e os três hooks. O Qwen pede aprovação, uma vez: o servidor com `qwen mcp approve cognoia` (depois disso `qwen mcp list` mostra *Connected*, conferido), e os hooks de projeto numa sessão interativa (sem aprovação, o modo headless avisa e não os roda).
- **Codex:** além da skill em `.agents/skills/` e do `AGENTS.md`, `setup codex` registra `[mcp_servers.cognoia]` em `.codex/config.toml` do projeto, que o Codex lê quando o projeto é confiável. Mantém as outras tabelas; se o TOML não abre, não mexe nele. Não testado ao vivo (Codex não instalado aqui); hooks do Codex continuam em espera.
- **Bug corrigido:** o guard antes de Grep/Read só reconhecia nomes do Claude Code (`Bash`, `Grep`, `Glob`, `Read`), e o matcher do `BeforeTool` do Gemini usava esses nomes. No Gemini CLI ele nunca disparava. Agora o matcher inclui `run_shell_command|grep_search|search_file_content|glob|read_file` e o hook traduz esses nomes (e `absolute_path`) antes de decidir.
- **Bug corrigido:** o marcador de Antigravity no `init` apontava para `.agent/skills/...` (caminho antigo), enquanto o setup grava em `.agents/`. O `init` não reconhecia Antigravity como configurado; agora o marcador é `.agents/mcp_config.json`, que só ele escreve. Os arquivos com caminho absoluto da máquina de Codex, Antigravity e Qwen entram na checagem de "não commitar".
- **Verificação:** `tests/test_other_agents.py`; `qwen mcp list` real no repositório de teste.

### ADR-046 — Aba Arquitetura, `cognoia diagram` e Diagnóstico por Módulo, sem LLM
- **Problema:** o grafo de símbolos (1157 nós neste repositório) responde "quem chama isto", mas não mostra o desenho do projeto: quais pastas existem, em que ordem dependem umas das outras e onde a dependência está errada. Ferramentas como o gitdiagram fazem isso pedindo a um LLM que leia a árvore de arquivos e trechos do código; aqui o custo em tokens a cada mudança não se paga.
- **Decisão 1 — tudo determinístico, a partir do grafo que já existe:** `ast_engine/architecture.py` agrega as arestas `CALLS/IMPORTS/INHERITS/...` por arquivo (ou por pasta, acima de 80 arquivos). Classes de ligação: `code` (alguma aresta EXTRACTED), `sql` (só uso de tabela) e `inferred` (só palpite por nome; não entra em camadas nem ciclos). Zero token de LLM; 0,01 s neste repositório.
- **Decisão 2 — camadas:** posição vertical pelo caminho mais longo no grafo de arquivos (quem chama fica acima). Ciclos são quebrados pela aresta mais leve de cada componente fortemente conexa, que vira o "ponto sugerido para cortar" (`upward`). Uma pasta cujos arquivos ficam a 2+ camadas de distância, com outra pasta começando no meio, é dividida em partes (`config.py` e `fault.py` descem como "cognoia (cont.)" em vez de puxar `cli.py` para baixo). Rótulo da pasta: o menor sufixo único do caminho.
- **Decisão 3 — diagnóstico (`diagnostics`):** ciclos com o corte sugerido; violações de camada, só quando o usuário declara `layers` (de cima para baixo, padrões gitignore) em `.cognoia/config.toml`, e só para ligações `code` (um nome de tabela parecido não conta); dependência de estável para instável (instabilidade de Martin I = usa/(usa+usado); I ≤ 0,3 com 3+ usuários dependendo de I ≥ 0,7); módulos grandes (símbolos ≥ máx(40, 3× mediana) e 8+ ligações); mais usados (6+) e que mais dependem (8+).
- **Decisão 4 — onde aparece:** aba "Arquitetura" no viewer (ligações entre pastas por padrão, entre arquivos ao passar o mouse; clique abre os símbolos do arquivo no grafo; também no `.html` exportado); `graph_overview(mode="architecture")` (alias `module`) com um resumo de ~1,3k tokens para agentes; `cognoia diagram` com texto, `--mermaid`, `--json`, `--files`, `--tests` e `-o arq.md` (Mermaid dentro de bloco cercado, que GitHub e editores desenham).
- **Do gitdiagram, adotado:** ligações no nível de componente (pasta) como vista padrão, exportação Mermaid/Markdown e uma vista compacta de arquitetura via MCP. **Rejeitado:** gerar o diagrama com LLM (custo por execução e resultado que muda a cada vez) e embutir a biblioteca Mermaid no viewer (vários MB; o viewer continua sem dependências e offline). Possível depois: o agente dar nome e descrição a cada pasta uma vez e guardá-los como memória.
- **Custo fixo:** schemas das tools 4617 → 4659 caracteres (novo modo no docstring de `graph_overview`).
- **Achados neste repositório:** ciclos `indexer ⇄ refresh` (corte `indexer → refresh`, 1 ligação) e `extract ⇄ sql_docs` (corte `extract → sql_docs`, 4); com camadas de exemplo, `storage/health.py` usa `memory_engine/safety.py` e `ast_engine/indexer.py` (camadas acima) e `storage/sync_jsonl.py` usa `safety.py`; `storage/db.py` (66 símbolos, usado por 17) e `agents/mcp_server.py` (40, usa 15) são os módulos grandes.
- **Verificação:** `tests/test_architecture.py` (camadas, ciclos, divisão de pasta, resumo de docstring, endpoint e exportação, camadas do config e violações, instabilidade, Mermaid, CLI e modo do MCP).

### ADR-047 — Repositório Aninhado Fora do Índice e Âncoras de Memória pelo Id Completo
- **Origem:** a própria análise do Cognoia sobre este repositório (2026-12-14).
- **Bug 1 — cópia de worktree indexada:** `.claude/worktrees/antigravity-mcp`, um git worktree antigo dentro do projeto, entrou no índice com 82 arquivos e 764 símbolos duplicados. `query_brain` e `inspect_context` chegavam a responder com a cópia em vez de `src/`. **Decisão:** pasta com `.git` (diretório de outro repositório ou arquivo de worktree) é outro repositório: `discover_files` não entra nela, `discover_single_file` (refresh ao vivo) a recusa, e o índice incremental (`--diff`) apaga arquivos que já estavam no grafo vindos de lá (`in_nested_repo`, com cache por pasta). Neste repositório: 1949 → 1189 nós.
- **Bug 2 — âncora "não encontrada" com o id certo:** id de nó no grafo tem o branch (`master:src/x.py::f`), mas as tools mostram o id curto (`src/x.py::f`), e é esse que o agente passa ao `remember`. A âncora era gravada como veio, nunca casava com o grafo (a memória nunca ficava obsoleta) e o `remember` avisava "Anchors not found". **Decisão:** `memory_engine/anchors.py::resolve_anchors` grava o id completo: id exato, id curto com o branch atual, ou nome solto quando há um único símbolo com esse nome; o que não resolve fica como veio e gera o aviso. Vale para o MCP e para o CLI. O `doctor` aponta links antigos nesses formatos e `doctor --fix` os religa (6 neste repositório).
- **Verificação:** `tests/test_nested_repo.py`; `tests/test_memory_protocol.py::test_remember_stores_short_ids_and_bare_names_as_full_ids`.

### ADR-048 — Ligações Refeitas Quando o Alvo Some, Sem Ciclos entre Módulos, `health` e `db.py` Reorganizados
- **Origem:** pendências que `cognoia diagram` mostrou neste repositório (ADR-046), feitas em 2026-12-14.
- **Bug — ligação perdida para sempre:** apagar um arquivo, ou tirar um símbolo dele, apaga também as ligações que chegam nele de outros arquivos (`ON DELETE CASCADE`). O índice incremental só relê os arquivos que o diff cita, então quem chamava o símbolo nunca era relido: se a função mudou de arquivo, a chamada sumia do grafo. Depois do ADR-047, as ligações que tinham sido resolvidas para a cópia do worktree (`sql_docs → extract`, `refresh → indexer`) sumiram assim. **Decisão:** antes de apagar arquivos ou trocar os nós de um arquivo, o indexador anota os arquivos com ligação para os nós que vão sumir (`_files_pointing_at`) e, depois, reextrai esses arquivos só para refazer as ligações: nós, hashes e embeddings deles não mudam, então não custa embedding.
- **Ciclo `indexer ⇄ refresh`:** a resolução de ligações (`_resolve_raw_edges` e auxiliares, ~250 linhas) saiu do `indexer` para `ast_engine/resolve.py` (`resolve_raw_edges`); `refresh` deixa de importar `indexer`.
- **Ciclo `extract ⇄ sql_docs`:** `RawEdgeRef` e `FileExtraction` saíram para `ast_engine/records.py`; `sql_docs` deixa de importar `extract`, e `extract` importa `sql_docs` no topo (antes, import adiado dentro da função).
- **`storage/health.py` → `cognoia/health.py`:** o `doctor` verifica banco, memórias e branches, e para isso chama `indexer` (branches apagadas) e `memory_engine.safety` (segredos). É rotina da aplicação, como `cli.py`; na camada de armazenamento, puxava dependências de camadas acima. `storage/sync_jsonl.py → memory_engine/safety.py` ficou: `safety` não importa nada do Cognoia.
- **`storage/db.py` (1265 linhas, 66 símbolos) dividido em mixins:** `CognoiaDB` fica com conexão, esquema, `ATTACH` e `stats` (220 linhas) e herda `CodeGraphStore` (`code_store.py`: arquivos, nós, ligações, FTS, estado do índice), `MemoryStore` (`memory_store.py`), `VectorStore` (`vector_store.py`) e `TelemetryStore` (`telemetry_store.py`); `base.py` declara os atributos comuns e `records.py` guarda os dataclasses, reexportados por `db.py`. Nenhum dos 46 imports de `CognoiaDB` mudou. **Rejeitado:** objetos separados (`db.memory.create(...)`): mudaria cada chamada no projeto e nos testes, sem ganho para quem lê.
- **Diagnóstico "estável depende de instável" ignora partes privadas:** depois da divisão, `cognoia diagram` acusava `db.py → code_store.py` etc., porque cada mixin tem um só usuário (I = 1). Um módulo usado por um único outro é parte privada dele (mixin, auxiliar separado), não dependência compartilhada: `_diagnostics` pula quando `fan_in` do alvo ≤ 1. Teste: `test_unstable_dependency_ignores_private_parts`.
- **Verificação:** `tests/test_relink_edges.py` (falha sem a correção); suíte inteira sem mudança nos testes de banco. Grafo deste repositório reparado (1497 → 2561 ligações) e conferido contra `index --full` de uma cópia: mesmas ligações. `cognoia diagram` sem ciclos.

### ADR-049 — `CognoiaToolService` em Arquivo Próprio e Teto das Tools de Volta a Menos de 4617
- **Origem:** último aviso de `cognoia diagram` (`agents/mcp_server.py`, 40 símbolos) e o teto `TOOLS_CEILING_CHARS` que o ADR-046 subiu de 4617 para 4659, contra a regra do próprio teste ("só desce").
- **Divisão:** a lógica das 7 tools (`CognoiaToolService`, auxiliares das respostas enxutas e estado da sessão) foi para `agents/tool_service.py`; `mcp_server.py` fica com o servidor FastMCP: instruções, `FirstCallContext`, `_tolerant` e os wrappers. Imports de `CognoiaToolService` em `agents/__init__.py` e nos testes apontam para o novo módulo.
- **Armadilha nos testes:** `tests/conftest.py` troca `get_embedder` em cada módulo que o importa pelo nome, com `raising=False`. A entrada antiga (`mcp_server`) passou a não existir em silêncio e 5 testes carregavam o BGE-M3 real (suíte de 7 s para 271 s). **Decisão:** a lista aponta para `tool_service` e a troca agora falha se o módulo listado não tiver `get_embedder`; saiu `claude_hooks`, que já não o importava.
- **Teto das tools:** `graph_overview` descreve os modos como `mode: stats|hubs|...` e `memory_ops` separa ações com `;` em vez de `·` (no JSON medido, cada `·` vira `\u00b7`, 6 caracteres). Total de 4659 para 4603; teto baixado para 4603.
- **Verificação:** suíte inteira (165) em 7 s; `cognoia diagram` sem nada a revisar.

### ADR-050 — Aba "Dados e IA": Tabelas, Índices de Texto e de Vetores, Modelos de IA e o Caminho entre Eles
- **Origem:** pedido do usuário (2026-12-14). O "uso de tabelas SQL" da aba Arquitetura mostrava só uma contagem; faltavam os outros elementos de dados (índices de vetores, busca textual) e o que passa por modelos de IA, e quais modelos.
- **Decisão 1 — detecção no texto completo, na extração:** `ast_engine/data_refs.py::scan_data_refs` roda em arquivos `code`, `schema`, `config` e `notebook` (o conteúdo no FTS é truncado, por isso não serve). Acha:
  - **tabelas:** `CREATE [VIRTUAL] TABLE/VIEW` (também dentro de strings no código), `__tablename__` de ORM, e o que cada trecho lê (`FROM`, `JOIN`) ou grava (`INSERT/REPLACE INTO`, `UPDATE … SET`, `DELETE FROM`, `MERGE INTO`), por palavra inteira;
  - **índices:** `USING fts5/vec0/…`, colunas `vector(N)` (pgvector) e `tsvector`, a dimensão em `float[N]`/`vector(N)`, e coleções de Chroma, Qdrant, LanceDB, Pinecone e FAISS (só se o arquivo importa a biblioteca);
  - **modelos:** literais com nome de modelo, classificados em `chat`, `embedding` ou `rerank`, com o fornecedor (pela organização `org/nome` ou pelo prefixo do nome); em arquivos de configuração, também linhas `model… = valor`;
  - **bibliotecas:** imports de SDKs de LLM, frameworks de IA, modelos locais, bancos vetoriais e bancos de dados (Python e JS/TS).
- **Filtros contra falso positivo:** SQL em minúsculas só conta com um verbo SQL e uma cláusula na mesma linha ou na vizinha, e nunca numa linha de comentário (`# select one from items` é prosa); `from x import y` do Python, `DELETE FROM` como leitura, `sqlite_*`/`pragma_*` e palavras comuns ficam de fora; nome de modelo com URL, extensão de arquivo, mais de duas barras ou sem dígito/`latest`/`:` (chat) é descartado. As tabelas de fornecedores do próprio `data_refs.py` são strings separadas por espaço, para o arquivo não se detectar.
- **Decisão 2 — guardado por arquivo:** tabela `data_refs` em `structure.db` (com `ON DELETE CASCADE` no arquivo), e cada referência leva o símbolo que a contém (`attach_holders`). Tabelas criadas no código viram nós `table` do grafo (`vec_dense` em `db.py`), como as de `.sql`.
- **Decisão 3 — ligações `QUERIES` vêm dos `data_refs`:** `resolve.py::link_queries` substitui a busca antiga por substring no FTS (que ligava `users_archive` a `users`). Para cada leitura ou escrita, o alvo é a tabela no mesmo arquivo, depois em `.sql`, depois fora de testes. As ligações continuam `INFERRED`, como a aba Arquitetura espera para a classe `sql`.
- **Sem reindexar tudo:** a chave de meta `data_refs:{branch}` (= `DATA_REFS_VERSION`) faz o primeiro `cognoia index` depois da atualização reextrair só os `data_refs` dos arquivos que não mudaram e criar os nós de tabela que faltam (só esses ganham embedding). Subir `INDEX_FORMAT_VERSION` recalcularia todos os embeddings. O refresh ao vivo também atualiza os `data_refs` dos arquivos editados.
- **Decisão 4 — caminho modelo → código → índice:** `data_view.py::_flows`. Chamada em objeto (`db.upsert_code_dense(...)`) não vira aresta `CALLS` no grafo. Por isso o caminho lê o corpo das funções que usam modelo ou biblioteca de IA e procura chamadas pelo nome às funções que leem ou gravam índices de vetores ou de texto, mais um passo pelas arestas `CALLS` resolvidas (no máximo 2 passos). Neste repositório: `BAAI/bge-m3 (FlagEmbedding) → index_repository → vec_dense (grava)`, `→ search → search_fts (lê)` e outros 4.
- **Onde aparece:**
  - aba **Dados e IA** no viewer (`data.js`), em três colunas: modelos e bibliotecas, arquivos, armazenamento (vetores, busca textual, tabelas). Passar o mouse destaca as ligações; clicar mostra quem cria, grava e lê, com "Abrir no grafo". Também no `.html` exportado;
  - `GET /api/data?tests=`;
  - `cognoia diagram --data` (texto, `--mermaid`, `--json`, `-o`);
  - `graph_overview(mode="data")`.
- **Custo fixo:** o docstring de `graph_overview` ganhou `data` e encurtou o resto para continuar em 4603 caracteres (o teto do ADR-049).
- **Não aparece (dito na aba e na resposta do MCP):** nomes montados em tempo de execução (`f"... {table}"`, a dimensão de `vec0` aqui é `FLOAT[{dim}]`), SQL dinâmico, chamadas a modelos sem o nome no código, e o conteúdo que vai para APIs externas.
- **Verificação:** `tests/test_data_view.py` (leitura e escrita, prosa e comentários ignorados, palavra inteira, pgvector/fts5/view/ORM/Chroma, classificação de modelos, nós de tabela e `QUERIES`, preenchimento sem reindexar, refresh, caminhos, resumo, Mermaid, endpoint, exportação, CLI e MCP). Aba conferida no Chromium headless (tema claro e escuro, seleção, "Abrir no grafo").

### ADR-051 — `/cg` Roda em Esforço Baixo (`effort: low`)
- **Origem:** análise local effort-router + RAG-Anything (seção 0.2, plano aprovado em 2026-12-14). O frontmatter de um comando é o único caminho automático para baixar o esforço de um turno no Claude Code.
- **Decisão:** `_CG_COMMAND` (`agents/setup.py`) ganha `effort: low`, ao lado de `model: sonnet`. O `/cg` é uma consulta ao grafo com roteiro fixo (`query_brain`, 1 ou 2 `inspect_context`, resposta curta); não precisa de raciocínio longo.
- **Conferido:** a doc oficial aceita `low|medium|high|xhigh|max` em comandos, vale "para o resto do turno", e o `CLAUDE_CODE_EFFORT_LEVEL` tem precedência. A doc não diz se vale no `claude -p`: testado no CLI 2.1.346 com um comando que devolve `${CLAUDE_EFFORT}`: `low` com o campo e `medium` sem ele.
- **Benchmark:** `run.py --cg` manda a pergunta como `/cg <pergunta>` aos braços com Cognoia. O braço sem `effort` usa o Cognoia do commit anterior pelo formato `NOME=BIN_DIR`. Resultado (6 tarefas de localizar e de fluxo, 2 repetições, Sonnet, `runs/20261214-222033`): 12/12 corretas nos dois braços; com `low`, 3,9 turnos contra 4,4, 2,9 ferramentas contra 3,4, 18% menos tokens de saída e 5% menos tokens no total. Em dólar, `low` saiu 10% mais caro, porque era sempre o primeiro do par e pagou a gravação do cache (135 mil contra 109 mil). O tempo médio foi de 23 s contra 17 s, puxado por duas sessões lentas da API. Ganho modesto, sem perda de acerto; amostra pequena.
- **Verificação:** `test_claudecode_cg_command_runs_on_sonnet_at_low_effort`.

### ADR-052 — Vetores de Código Reaproveitados por Símbolo, pela Chave do Texto
- **Origem:** mudar uma função recalculava os vetores de todos os símbolos do arquivo. O reuso só existia entre branches e com o arquivo inteiro idêntico. Os embeddings rodam na CPU (BGE-M3), o passo mais caro da indexação.
- **Decisão:** a chave de um vetor é `sha256(modelo, dimensão, texto exato enviado ao modelo)`, na tabela `vec_keys`. `body_hash` não serve: não cobre nome, assinatura nem o recorte de 1500 caracteres. Na indexação, para cada símbolo extraído:
  - se a chave é a mesma e os vetores existem (com a dimensão certa), nada é feito;
  - se outro nó, de qualquer branch, tem a mesma chave, os vetores dele são copiados. Isso cobre função movida de arquivo e branch nova, e substitui o reuso por `file_hash`;
  - senão, o símbolo é codificado e ganha a chave.
- **Texto do embedding:** `code_embedding_text(nome, assinatura, conteúdo)`. O conteúdo é o mesmo gravado no FTS (`content_for_fts`, ou assinatura/nome se vazio), para a fase 2 do ADR-053 poder remontar o texto a partir do banco. Os poucos nós sem conteúdo mudam de texto e são recodificados uma vez.
- **Caminho e classe no texto (testado e descartado):** A/B em cópias do banco, recodificando todos os nós nos dois braços, com `run_eval` nas 22 perguntas de `.cognoia/eval.jsonl`. Acrescentar `caminho Classe.nome` ao texto deu híbrido hit@1 59% → 59%, hit@3 77% → 73%, MRR 0,659 → 0,663. Sem ganho: o texto fica como está.
- **Vetores de antes (sem chave):** ganham a chave uma vez, a partir do texto no FTS (`_backfill_vec_keys`), mas só em branches com a última execução completa (`index_state` e sem `vec_pending`), nunca em arquivos `lite:` (o refresh trocou o texto e não o vetor) nem em nós sem conteúdo (não dá para saber de qual texto o vetor veio). Antes de reextrair um arquivo, os vetores sem chave dele são apagados (`drop_unkeyed_code_vectors`): só são confiáveis enquanto o texto é o gravado.
- **Bug corrigido:** `replace_file_nodes` não apagava os vetores dos símbolos removidos (neste repositório: 1397 vetores esparsos para 1314 nós). Agora ele continua sem apagar, para um símbolo movido ainda ser doador, e `prune_orphan_code_vectors` limpa no fim da indexação vetores e chaves sem nó.
- **`--full` continua recalculando tudo:** é a saída explícita para quem desconfia do índice.
- **Verificação:** `tests/test_branch_vector_reuse.py` (editar 1 função codifica só ela; função movida não é recodificada e o vetor antigo some; vetores sem chave são adotados e os do arquivo alterado, recodificados). Os 3 testes novos falham no código anterior. Medido numa cópia deste repositório: depois de editar 1 função de `code_store.py`, o reindex codificou 1 símbolo e reaproveitou 26 (a versão anterior codificou os 27), em 26 s contra 36 s; quase todo o resto é o carregamento do modelo.

### ADR-053 — Indexação em Duas Fases: Grafo Primeiro, Vetores Depois
- **Origem:** a ordem era nós, vetores, ligações, métricas e `index_state`. Num repositório grande, o grafo ficava sem ligações durante os minutos de embeddings, e uma interrupção ali jogava fora o trabalho do grafo.
- **Decisão:** fase 1 = nós, ligações, `link_queries`, métricas, `index_state`. Fase 2 = vetores de código e de memórias. Antes do `index_state`, se há nós novos e vetores ligados, grava-se `vec_pending:{branch}` na tabela `meta`. Ela só é apagada quando a fase 2 termina. Se a fase 2 morre, a próxima execução, que não vê arquivo mudado, põe todos os nós da branch como candidatos, e as chaves do ADR-052 pulam os já feitos.
- **Mudança de propósito:** `tests/test_interrupted_index.py` exigia 0 ligações após interrupção nos vetores. Agora exige o grafo completo e os vetores terminados na próxima execução. A garantia antiga (morrer antes das ligações faz a próxima execução refazer tudo) continua testada, com a falha simulada em `resolve_raw_edges`.
- **Concorrência com o refresh:** o refresh ao vivo só respeita a trava do hook do Git e, com o `index_state` gravado mais cedo, pode rodar durante a fase 2. As escritas da fase 2 são transações curtas por lote (`busy_timeout` de 5 s). Um símbolo trocado pelo refresh nesse meio-tempo fica com o vetor e a chave do texto antigo, e a próxima indexação vê a chave diferente e recalcula.

### ADR-054 — Fontes Externas: Outro Repositório, Pasta, Dump do gitingest ou Arquivo Grande Vira um Grafo Próprio
- **Origem:** colar um repositório inteiro (gitingest, arquivo grande) na conversa gasta o contexto lendo tudo. A ideia é tratar a entrada grande como se trata o projeto: indexar uma vez e consultar só as partes necessárias.
- **Decisão:** `cognoia ingest ORIGEM [--name] [--vec] [--full]` aceita pasta, URL git (clone raso, reaproveitado com fetch + reset nas atualizações), dump `.txt` do gitingest (desempacotado com proteção contra `../`) ou arquivo único. Cada fonte fica em `sources_home()/<nome>/` (`$COGNOIA_SOURCES_DIR` ou `~/.local/share/cognoia/sources`), com `source.json`, `data/` (bancos) e `tree/` (cópia ou clone). Nada é gravado na árvore lida, e o grafo do projeto não se mistura com o da fonte.
- **Mesmo motor:** a fonte é indexada pelo indexador normal. `config.register_data_dir(raiz, data_dir)` desvia `cognoia_dir()` para a pasta da fonte, então as ferramentas de consulta funcionam sem caminho especial.
- **Vetores por pasta, depois:** por padrão só grafo + FTS (o Redis inteiro levou 19 s e 235 MB; vetores de 7,6 mil símbolos levam ~2 h na CPU). `cognoia sources vec NOME PASTA` acrescenta vetores a uma pasta, com prioridade baixa (nice 10), e lembra a pasta em `vec_folders` para refazer na atualização. As chaves do ADR-052 tornam a retomada barata.
- **MCP:** as tools `query_brain`, `inspect_context`, `graph_overview` e `trace_path` ganham o parâmetro `source`; a tool nova `sources` (list | add | status | vec) roda o ingest como job em segundo plano (`job.json`, `job.log`) e responde na hora. O serviço da fonte usa `refresh=False` (a fonte não muda sozinha) e `state_root` próprio.
- **Teto do schema das tools:** subiu de 4603 para 5459 caracteres (8 tools). Aceito de propósito: o parâmetro `source` em 4 tools e a tool `sources` são o único jeito de o agente consultar uma fonte sem sair do MCP. Cada descrição foi mantida no mínimo.
- **Colagem grande:** o hook `UserPromptSubmit` vê uma mensagem com 40 mil caracteres ou mais e pede ao agente, uma vez, que sugira passar o caminho ou a URL. Não indexa sozinho: o texto colado não tem caminho para atualizar, e o usuário decide.
- **Verificação:** `tests/test_sources.py` (gitingest, travessia, nomes, pasta, arquivo único, vetores por pasta, job, MCP com `source`, CLI).

### ADR-055 — Mapa por Pastas para Repositórios Grandes
- **Status:** a aba Mapa foi removida (substituída pelo ADR-065). Continuam valendo `/api/graph?path=`, `needs_scope` e as correções do diagnóstico.
- **Origem:** o grafo do navegador para em 3000 símbolos (ADR-033). Um repositório de 50 mil ou 600 mil símbolos precisa de uma visão geral e de um jeito de descer até o detalhe sem carregar tudo.
- **Decisão:** `ast_engine/folder_map.py`. `FolderIndex` guarda, por arquivo, o número de símbolos e o número de ligações de código para cada outro arquivo (uma consulta agregada). Um nível de qualquer pasta é uma soma sobre esse índice, sem tocar nos símbolos: `folder_level` (filhos com símbolos, arquivos, memórias e ligações; no máximo 150 caixas, o resto vira "(outros)"; as 400 ligações mais fortes) e `folder_detail` (símbolos mais usados, para onde aponta, quem aponta para cá).
- **Viewer:** rotas `/api/map` e `/api/map/detail`; aba **Mapa** (treemap, área ∝ símbolos, ligações ao passar o mouse, migalhas, Backspace sobe); `/api/graph?path=` devolve o grafo só daquela pasta, com as duas pontas de cada ligação dentro dela. A aba Mapa abre sozinha quando o projeto passa de 3000 símbolos; acima de 50 mil, `/api/graph` sem caminho devolve `needs_scope` em vez de cortar. Projetos pequenos não mudam.
- **Cache:** o `FolderIndex` e o diagnóstico ficam em memória até o banco mudar. O carimbo é o mtime do banco e do `-wal`, lido **antes** de abrir a conexão: abrir o banco mexe no `-wal`, e o cache nunca acertava.
- **Abas lentas em repositório grande (corrigido junto):** no `fs/` do Linux (45 mil símbolos), o diagnóstico passava de 10 minutos. Três causas: closeness calculado para todos os nós (uma BFS por nó), as listas de chokepoints e de fan-in/fan-out montando a entrada de milhares de nós antes de cortar no top 5, e a busca de símbolos sem uso rodando uma regex por símbolo em todas as linhas do projeto. Agora o closeness é calculado só para os nós exibidos (mesma fórmula do networkx, sem copiar o grafo), as listas cortam antes, e o texto do projeto é lido uma vez contando identificadores. Resultado: 15 s na primeira vez, 0,01 s depois (cache). Arquitetura 0,6 s, Dados 0,2 s.
- **Medido no `fs/` do Linux:** nível raiz 0,2 s (150 caixas, 1510 ligações), níveis seguintes 0,01 s, grafo de `ext4` 0,12 s.
- **Verificação:** `tests/test_folder_map.py` (nível raiz e interno, direção das ligações, ligações para fora, "(outros)" sem perder símbolos, detalhe, grafo por pasta, `needs_scope`, payload do mapa).

### ADR-056 — C/C++: Funções Definidas por Macro, `#include` pelo Caminho, `static` Fora dos Palpites
- **Origem:** medido no kernel do Linux e no Redis como bancada (qualquer projeto C/C++ grande tem os mesmos padrões). Havia símbolos falsos (`for_each_possible_cpu` ×179, `scoped_guard`, `if`, blocos `namespace`, `TEST_BEGIN` ×442), os `#include` eram ligados por nome de arquivo a qualquer coisa (`portability.h` → `with.py`) e todas as chamadas entre arquivos eram palpites (INFERRED).
- **Extração:** só conta como função uma definição com `function_declarator`. `MACRO(nome) { }` e `MACRO(nome, ...)` seguidos de bloco no topo do arquivo viram a função `nome` (padrão de `SYSCALL_DEFINE`, `TEST_BEGIN`). Macros de laço ou guarda dentro de uma função não viram símbolo.
- **Resolução:** `#include "x.h"` procura primeiro relativo ao arquivo, depois por sufixo do caminho, e entre vários escolhe o mais próximo. Incluir `x.h` torna o `x.c` ao lado alcançável. Funções `static` de um `.c` não recebem chamadas de outro arquivo. Entre candidatos de mesmo nome, ganha o do diretório mais próximo.
- **Medido em `fs/` do Linux:** ligações por include 295 → 9425; chamadas entre arquivos confirmadas 2 → 34.646; palpites 65.861 → 29.575; pares ambíguos 2566 → 226. O que sobra de ambíguo são variantes reais de `#ifdef` (`mutex_lock` em `mutex.c` e `rtmutex_api.c`).
- **Limite conhecido:** listas de macro como `BTF_ID(...)` em sequência ficam numa assinatura enorme.
- **Arquivo muito aninhado:** um arquivo gerado ou minificado com milhares de níveis estourava a recursão da extração e derrubava a indexação inteira (aconteceu no kernel completo, depois de 8 minutos). Agora esse arquivo fica com os símbolos achados até ali e o resto segue. Vale para qualquer linguagem.
- **Verificação:** `tests/test_c_family.py` (funções por macro, macro dentro de função, `namespace`, include ao lado, `static` filtrado, candidato mais próximo) e `test_deeply_nested_file_does_not_abort_extraction`.

### ADR-057 — JS/TS, Rust e gtest: Nomes de Funções Ligadas e Imports pelo Caminho Real
- **Origem:** validação em repositórios grandes de outras linguagens (excalidraw e vue no frontend, tokio em Rust, leveldb em C++). No excalidraw, 532 de 850 arquivos de código não tinham nenhum símbolo: `const A = () => {}` não gerava nada, e uma arrow solta `f => f.x` virava a função `f` (o nome do parâmetro). Imports de pacotes do workspace (`@excalidraw/common`) eram ligados por palpite a qualquer arquivo chamado `common` (3587 imports INFERRED). Em Rust, `use crate::runtime::task::Id` virava quatro imports (`crate`, `runtime`, `task`, `Id`) ligados a qualquer arquivo com esse nome (5695 INFERRED), e `Vec::new()` caía em qualquer `new` alcançável. No C++, `TEST_F(Suite, Nome) { }` virava mais uma função `TEST_F` (×179 no leveldb).
- **JS/TS:** `arrow_function` e `function_expression` sem nome próprio recebem o nome a que estão ligadas: `variable_declarator`, `assignment_expression` (a propriedade de `obj.f = ...`), `pair` de objeto e campo de classe, também através de `as`/`satisfies`/parênteses e de `memo`/`forwardRef`/`useCallback`/`observer`/`debounce`/`throttle`/`defineComponent` (só quando a função é o primeiro argumento). A assinatura é a do vínculo (`B = (x: number) =>`). Callbacks soltos não viram símbolo; as chamadas deles já entram na função que os contém (`_collect_calls` percorre o corpo inteiro).
- **Imports JS/TS:** um especificador não relativo é procurado nos pacotes do repositório (`name` de cada `package.json` indexado, com `src/<sub>`, `<sub>`, `src/index`, `index` e os campos `source`/`module`/`main`/`types`) e nos `paths` de `tsconfig*.json`/`jsconfig.json` (com `baseUrl`; comentários e vírgulas finais aceitos). Se nada casar, não há aresta: `react` é dependência de fora. A extensão `.js` em import relativo de código TS é ignorada.
- **Rust:** `use` gera o caminho inteiro de cada item (expandindo `{a, b::{C}}`, `self`, `as`, `*`) e `mod foo;` gera `self::foo`. A resolução parte do `src/` da crate (`crate::`), do diretório do módulo atual (`self::`, `super::`, ou nome de módulo irmão) ou do `src/` de outra crate do workspace (nome do `Cargo.toml`, `-` vira `_`), e fica com o prefixo mais longo que é arquivo de módulo (`x.rs`, `x/mod.rs`, `lib.rs`/`main.rs`). Os imports de um arquivo de módulo importado (`mod.rs`, `lib.rs`, ou `x.rs` com pasta `x/`) contam como importados, para cobrir `pub use`. Chamadas `Tipo::metodo()` guardam o tipo (`type_qualifier`) e só ligam a `Tipo.metodo`; `Self::` usa o tipo do `impl` de quem chama; um tipo de fora (`Vec`, `Arc`) não liga a nada.
- **gtest:** `function_definition` sem tipo de retorno, com declarador em MAIÚSCULAS e argumentos que são nomes simples vira `Suite.Nome`.
- **Medido:** excalidraw: arquivos sem símbolo 532 → 126; chamadas entre arquivos EXTRACTED 77 → 2589; imports INFERRED 3587 → 0 (EXTRACTED 3255 → 4103). vue: imports EXTRACTED 1240 → 1676, INFERRED 35 → 0. tokio: imports INFERRED 5695 → 0 (1990 EXTRACTED); alvos por (chamador, nome) 2,0 → 1,34; chamadas entre arquivos EXTRACTED 13.072 → 3871, porque grande parte das antigas vinha de imports falsos e de `Tipo::new` ligado a qualquer `new` (amostras das restantes conferem). leveldb: `TEST_F`/`TEST` somem do topo de nomes repetidos.
- **Limites conhecidos:** caminhos `modulo::funcao()` em minúsculas continuam sem filtro pelo módulo; `use super::*` dentro de um `mod tests { }` inline aponta para o módulo pai do arquivo, não para o próprio arquivo (o mesmo arquivo já é procurado primeiro).
- **Verificação:** `tests/test_js_function_names.py`, `tests/test_rust_imports.py`, `test_gtest_style_macro_is_named_after_suite_and_test` e `tests/test_extract_ids.py` (ids únicos agora com funções de mesmo nome em objetos na mesma linha).

### ADR-058 — Extração em Paralelo na Indexação
- **Origem:** a leitura tree-sitter de cada arquivo é independente e era o grosso do tempo da indexação de repositórios grandes, em um só núcleo.
- **Decisão:** `extract_many` usa `ProcessPoolExecutor` (`chunksize=16`) quando há `PARALLEL_MIN_FILES = 200` arquivos ou mais para processar, com `COGNOIA_INDEX_WORKERS` processos (padrão: núcleos − 1, no máximo 8). Os resultados voltam na ordem dos arquivos, então o grafo é idêntico ao da leitura em série. A gravação no banco e a resolução continuam no processo principal.
- **Falha:** se o pool não puder começar ou morrer (`BrokenProcessPool`, `OSError`, ou o `RuntimeError` de um script sem `if __name__ == "__main__"` no método forkserver, padrão do Python 3.14), os arquivos restantes são lidos em série no próprio processo. Abaixo de 200 arquivos (atualização incremental típica) não vale o custo de subir processos.
- **Medido:** cópia de `kernel/` do Linux: 30,4 s com 1 processo, 21,1 s com 8, mesma contagem de nós e arestas (23.123 nós; CALLS 27.123 EXTRACTED e 12.542 INFERRED; 606 IMPORTS). O ganho é limitado pela resolução e gravação, que seguem em série.
- **Verificação:** `tests/test_parallel_index.py` (grafo paralelo igual ao em série, com o pool de fato usado; pool quebrado cai para série).

### ADR-059 — Impacto das Mudanças pelo `git diff` e pelo Grafo ao Contrário
- **Origem:** comparação com o Understand-Anything, que mostra o impacto de um diff no grafo. O Cognoia já tinha o grafo e o `git diff`, mas nenhum jeito de perguntar "o que esta mudança pode quebrar?".
- **Decisão:** `ast_engine/impact.py`. `changed_lines` lê a árvore de trabalho contra uma base (`HEAD` por padrão) com pygit2, com arquivos não rastreados e `context_lines=0`, e devolve, por arquivo, os intervalos de linhas novas de cada trecho; arquivo novo, não rastreado ou apagado conta inteiro. Arquivos ignorados (`.cognoia/`) ficam fora. `diff_impact` marca como **alterados** os símbolos cujas linhas cruzam esses intervalos (o nó de arquivo só conta se o arquivo inteiro é novo) e anda o grafo ao contrário por CALLS, IMPORTS, INHERITS, IMPLEMENTS, REFERENCES, QUERIES e CELL_USES, até 3 passos (1 a 6), guardando a distância e por qual ligação cada **impactado** foi alcançado. Testes impactados são marcados (`is_test_path`).
- **Onde aparece:** `cognoia impact` (`--base`, `--depth`, `--json`), `/api/impact` e a seção "Impacto das mudanças" do viewer (vermelho para alterados, âmbar mais fraco com a distância, o resto apagado), e `graph_overview(mode="impact")` com linhas compactas (no máximo 60, sem ids).
- **Limites:** usa o grafo do último índice, então arquivos que ele não conhece vão para `unindexed_files`. Ligações INFERRED também propagam (pode haver falsos positivos). Sem repositório, base desconhecida ou HEAD sem commit: `available: false`.
- **Medido:** no próprio Cognoia contra `HEAD~1`: 22 arquivos, 85 símbolos alterados, 114 impactados (93 testes), por distância 58 / 47 / 9.
- **Verificação:** `tests/test_impact.py` (corpo alterado marca o símbolo e não o vizinho, distâncias e ligação, teste marcado, arquivo novo não indexado, `.cognoia/` ignorado, `max_depth`, árvore limpa, base ruim, sem git, CLI, MCP e rota do viewer).

### ADR-060 — Papéis dos Arquivos pelo Caminho, Só Descritivos
- **Origem:** o Understand-Anything classifica camadas com LLM. Aqui a pergunta era se regras de caminho bastam para dizer o papel de cada arquivo em projetos reais (frontend, Rust, C/C++), sem custo de tokens.
- **Decisão:** `ast_engine/roles.py`. `path_role` dá um entre ui, cli, api, core, data, util, config e test, nesta ordem de regras: teste; `main`/`__main__` é cli; palavras do nome do arquivo (separadas por `_ - .` e camelCase); palavras fracas de interface (`view`, `hook`, `layout`, `template`, `style`, `theme`) só com extensão de UI ou JS; pastas, da mais funda para a raiz; extensão (`.tsx`, `.vue`, `.css` → ui; `.sql`, `.prisma`, `.graphql` → data); o resto é core. Pastas recebem o papel pelo mesmo critério. `build_architecture` põe `role` em cada módulo e grupo e a legenda em `roles`; `architecture_summary` lista arquivos por papel. Na aba Arquitetura, o papel aparece no canto da caixa e a seção "Papéis" destaca os arquivos de um papel.
- **`is_test_path` ampliado:** `__tests__/`, `*.spec.ts`, `*.test.js`, `*_test.go`, `conftest.py`. Antes os testes do vue (`__tests__/*.spec.ts`) contavam como código.
- **Rejeitado: avisos de camada pelos papéis.** Medimos "papel de baixo usando papel de cima" (por exemplo, util usando core, data usando ui): excalidraw 20, vue 16, tokio 23, leveldb 8 avisos, quase todos padrões normais (ações usando componentes, utilitários usando o núcleo, tudo incluindo `include/leveldb`). Ruído demais para um aviso. A conferência de camadas continua sendo a explícita (`layers` no `config.toml`, ADR-046).
- **Ajustes vindos da medição:** `env`/`environment` saíram de config (`env_windows.cc` é código do leveldb); `hooks.py` e `data_view.py` em Python não são UI (por isso as palavras fracas exigem extensão de UI/JS).
- **Medido:** Cognoia: test 51, core 37, data 11, ui 4, api 2, cli 1, config 1. excalidraw: ui 308, core 242, test 197. tokio: core 351, test 308, util 148. Erros conhecidos: `keyboardNavHandlers.ts` sai como api, `defineOptions.ts` como config.
- **Verificação:** `tests/test_roles.py` (casos por linguagem, pastas, testes JS/spec, papéis na arquitetura e no resumo).

### ADR-061 — Tour Guiado Determinístico pelo Grafo
- **Origem:** o Understand-Anything gera um tour do projeto com LLM. Um roteiro de leitura pode sair só do grafo, igual a cada execução e sem tokens.
- **Decisão:** `ast_engine/tour.py`, `build_tour` (até 12 passos, 3 a 30). Considera funções, métodos, classes, interfaces, enums e tabelas, fora testes e pastas periféricas (`examples`, `benchmarks`, `demo`, `fuzz`, `scripts`, `deps`, `vendor`, `third_party`, `external`, `node_modules`, `docs`). Usa as ligações de fluxo (CALLS, INHERITS, IMPLEMENTS, REFERENCES, QUERIES, CELL_USES); fan-in conta chamadores distintos. Importância = `sqrt(fan_in) × log2(2 + min(usa, 30))`, para que uma folha muito chamada (um `strlen`) não domine.
  1. **Pontos de entrada:** fan-in 0, chama ao menos 2, nome público e que não é invólucro (`wrapper`, `inner`, `callback`...); nomes convencionais (`main`, `app`, `cli`...) e arquivos de papel cli/api primeiro, depois quem alcança mais (até 4 passos). Até 3, cada um alcançando ao menos 3 símbolos.
  2. **Centros das maiores comunidades** (tamanho ≥ 4): o membro público de maior importância, com fan-in ≥ 2.
  3. Até 2 **tabelas** mais usadas, depois os **mais usados** (fan-in ≥ 2) por importância.
  - No máximo um passo por arquivo. Ordem: distância a partir dos pontos de entrada (BFS), depois fan-in.
- Cada passo traz o motivo em texto, o papel (ADR-060), o resumo do arquivo, quem usa, o que usa e quais outros passos ele chama.
- **Onde aparece:** `cognoia tour` (`--limit`, `--json`, `--source`), `/api/tour`, a seção "Tour guiado" do viewer (Anterior / Próximo, cada passo leva o grafo ao símbolo) e `graph_overview(mode="tour")`.
- **Erro achado nos testes:** a seleção dos mais usados parava (`break`) no primeiro com fan-in < 2, mas a ordem é por importância, que também pesa o fan-out: um símbolo com um chamador e muitas chamadas encerrava a lista antes dos hubs. Agora filtra antes de ordenar.
- **Medido:** Cognoia: `init`, `run_job`, `do_GET`, `CognoiaDB`, `get_git_context`, `code_nodes`... vue: `mount`, `patch`, `genNode`... redis: os três `main`, `sds`/`zmalloc`/`dict`, `decrRefCount`, `addReply`.
- **Limite:** depende da qualidade das ligações. No tokio (Rust), com menos chamadas resolvidas (ADR-057), os centros e hubs saem menos certeiros.
- **Verificação:** `tests/test_tour.py` (ponto de entrada primeiro, um passo por arquivo, testes e exemplos fora, resultado igual em duas execuções, CLI, MCP e rota do viewer).

### ADR-062 — Busca Aproximada no Viewer
- **Origem:** a busca do viewer era `includes` da frase inteira: `git ctx` ou `idxrepo` não achavam nada.
- **Decisão:** em `viewer.js`, cada palavra da busca precisa bater (E). Pontos por palavra: nome igual 100, começo do nome 85, começo de uma parte (camelCase, snake_case, ponto) 70, dentro do nome 55, iniciais (`ggc` → `get_git_context`) 50, letras salteadas num trecho de até 2,5× o tamanho da palavra 20 a 40, caminho 20, corpo 8. Ordena por pontos, depois pelo nome mais curto. A chave de busca de cada nó é calculada uma vez.
- **Por que no navegador:** o viewer já tem todos os nós carregados; a busca do MCP (`query_brain`, FTS5 + vetores) não muda.

### ADR-063 — Indexação Não Segura o Banco Enquanto o Modelo Codifica
- **Origem:** logo depois de um commit, `remember` e `query_brain` falharam com `database is locked`. O hook `post-commit` rodava `cognoia index --diff`, e a escrita ficou presa por mais de um minuto.
- **Causa:** em `embed_code_nodes`, a fase de reuso (`copy_code_vectors`, `set_vec_key`) gravava sem commit, e o SQLite abre a transação na primeira escrita. O modelo, carregado só no primeiro `encode`, subia e codificava o primeiro lote com a trava de escrita do `structure.db` aberta: dezenas de segundos na CPU, contra um `busy_timeout` de 5 s. O mesmo acontecia com a poda de vetores órfãos antes do backfill dos vetores das memórias, que só gravava tudo no fim.
- **Decisão:** commit antes de qualquer codificação (depois da fase de reuso e da poda) e um commit por lote no backfill das memórias. Assim nenhuma trava de escrita fica aberta enquanto o modelo trabalha.
- **Verificação:** `test_no_write_lock_is_held_while_encoding` faz, durante cada `encode`, uma escrita de outra conexão com `timeout=0`. Falha sem a correção e passa com ela.

### ADR-064 — Perguntas de Avaliação Geradas por LLM Local
- **Origem:** o `.cognoia/eval.jsonl` tinha 22 perguntas. Com tão poucas, uma diferença entre modos de busca ou modelos de embedding (ONNX int8 contra FlagEmbedding, rerankers) não se distingue do acaso.
- **Decisão:** `cognoia eval generate` (`memory_engine/eval_gen.py`) sorteia funções, métodos e classes (fora de testes, exemplos, benchmarks e vendor; pelo menos 4 linhas) e memórias ativas (sem handoffs de sessão), e pede a um modelo do Ollama, em temperatura 0 e seed fixa, a pergunta de quem procura aquilo sem saber o nome. Grava em `.cognoia/eval.generated.jsonl`, separado do conjunto escrito à mão, no mesmo formato, com `"source": "llm:<modelo>"`.
- **Rejeitado:** usar a primeira frase da docstring como pergunta. O FTS indexa o corpo com a docstring, então o texto ganharia de graça.
- **Filtro de vazamento:** descarta a pergunta que cita o nome do símbolo, o nome do arquivo ou uma palavra `snake_case`/`camelCase` do trecho; nas memórias, o título ou palavras de código do corpo. No primeiro teste, uma pergunta de memória citou `build_tour`, o que levou a estender o filtro às memórias. As chamadas ao modelo têm limite de 3× o pedido.
- **Medido (127 perguntas, `qwen3.5:4b`, cerca de 2,7 s cada):** hit@6 de memórias 25/27; de código, 22/100 no híbrido e 8/100 só com texto. Nas perguntas de código, trechos de documentação ocupam em média 3,5 dos 6 primeiros lugares; sem eles, 44/100. O conjunto manual continua em 77% no híbrido, mas foi escrito por quem conhece o código.
- **Próximo passo:** limitar quantos trechos de documentação entram no top-k de uma busca de código, medido com este conjunto (feito no ADR-066).
- **Verificação:** `tests/test_eval_gen.py` (alvos sem testes e sem funções curtas, ordem igual com a mesma seed, filtro de vazamento, limite de chamadas, `--append` sem repetir alvos, arquivo lido por `load_cases`), com o LLM falso.

### ADR-065 — Arquitetura no Lugar do Mapa: Entrar em Pastas, Chamadas por Seta, Impacto Pintado
- **Origem:** no uso, o Mapa (treemap, ADR-055) foi achado confuso e pouco útil. Duas visões do mesmo projeto por pastas dividiam o esforço. Decisão do usuário: remover o Mapa e tornar o diagrama de arquitetura útil no dia a dia.
- **Removido:** `ast_engine/folder_map.py`, `static/map.js`, `/api/map`, `/api/map/detail` e `tests/test_folder_map.py`. Os avisos do grafo que apontavam para o Mapa agora apontam para a aba Arquitetura, que abre sozinha quando o grafo ficaria cortado (mais de 3000 símbolos).
- **Entrar numa pasta:** `build_architecture(..., scope=)` limita o diagrama a uma pasta. Dentro dela, os arquivos soltos continuam arquivos e só as subpastas são agrupadas pelo limite de 80 caixas; antes, tudo virava uma caixa igual à própria pasta. Cada módulo traz `kind` (file/folder) e as ligações com fora da pasta (`ext_in`, `ext_out`). No viewer: duplo clique, "Entrar na pasta", caminho no topo, Backspace e `#arquitetura:<pasta>` no link.
- **Resolução exata dos módulos:** quando subpastas viram caixas próprias, uma caixa de pasta rasa só contém os arquivos diretos dela. Casar por prefixo de caminho errava isso, então `_module_map` devolve o módulo de cada arquivo, usado pelo diagrama, pelas camadas e pela lista de chamadas.
- **Chamadas por seta:** `edge_links(src, dst)` (rota `/api/architecture/edge`) lista as ligações de símbolo por trás de uma seta, com origem, destino e linha, até 300, usando tabelas temporárias com os arquivos de cada ponta.
- **Impacto pintado:** `diff_impact` ganhou `per_file` (alterados, afetados e menor distância por arquivo, sem o corte de 300 das listas). A aba pinta cada caixa: alterado, uso direto, afetado mais longe.
- **Export estático:** sem servidor, o diagrama aparece, mas entrar em pastas, listar chamadas e pintar impacto ficam escondidos.
- **Medido no `fs/` do Linux (47 mil símbolos):** raiz 0,9 s (75 pastas, 272 ligações); `ext4` 0,3 s (71 arquivos, 823 ligações para fora); `btrfs` 0,4 s (113 arquivos); as 141 chamadas de uma seta em `nfs` 0,01 s.
- **Verificação:** `tests/test_viewer_scope.py` (escopo, ligações para fora, arquivos soltos e subpastas, chamadas por seta com direção, tabelas temporárias esvaziadas), `per_file` em `tests/test_impact.py`, e o viewer conferido num navegador headless (entrar, subir, seta, pintar, sem erros de JS).

### ADR-066 — Documentação Só Preenche o que Sobra numa Busca de Código
- **Origem:** com o conjunto gerado (ADR-064), trechos de documentação ocupavam em média 3,5 dos 6 primeiros lugares nas perguntas de código, mesmo com o peso de 0,7 para resultados amplos (seções de documentação, arquivos inteiros e testes). O peso só muda a ordem dentro da fusão RRF, e um trecho que aparece no topo do FTS e dos vetores ainda vence um símbolo que aparece no meio.
- **Decisão:** `BROAD_HIT_CAP` em `memory_engine/retriever.py`, por escopo: em `code`, nenhum resultado amplo fica à frente dos símbolos (só preenchem lugares que sobram); em `all`, no máximo um; em `memory` não se aplica. O peso de 0,7 continua. A montagem dos resultados também passou a completar o `limit` quando um candidato não existe mais (antes devolvia menos).
- **Por que `all` mantém um:** com limite zero em `all`, o conjunto manual perdeu "quais arquivos o cognoia cria no repositório" e "como tirar o cognoia de um projeto", cujas respostas são seções do README.
- **Medido (híbrido, top 6, este repositório):**

| Configuração | código gerado (100) hit@1 / hit@6 / MRR | manual (22) hit@1 / hit@6 / MRR |
|---|---|---|
| antes (peso 0,7, sem limite) | 0,10 / 0,19 / 0,13 | 0,59 / 0,77 / 0,64 |
| peso 0,35, sem limite | 0,26 / 0,69 / 0,41 | 0,55 / 0,86 / 0,65 |
| limite 1 nos dois escopos | 0,10 / 0,69 / 0,30 | 0,59 / 0,86 / 0,70 |
| limite 0 nos dois escopos | 0,29 / 0,72 / 0,44 | 0,59 / 0,82 / 0,67 |
| **escolhido: 0 em `code`, 1 em `all`** | **0,29 / 0,72 / 0,44** | **0,73 / 0,91 / 0,79** |

  Memórias geradas (27): 0,78 / 0,93 / 0,84 em todas as configurações. Limite 2 em `all` deu o mesmo resultado que 1; ficou 1 para não ocupar o recall do prompt (3 lugares).
- **Limite:** o conjunto gerado nunca espera documentação como resposta, então favorece este ajuste; por isso a escolha foi conferida com o conjunto manual, que espera.
- **Verificação:** `test_doc_sections_only_fill_slots_left_by_symbols` (peso 1,0 para isolar o limite; falha sem ele), mais os testes de ordenação existentes.

### ADR-067 — Backend ONNX int8 para BGE-M3 (Sem PyTorch) e Troca Segura de Espaço Vetorial
- **Origem:** o extra `[vec]` (`FlagEmbedding`) puxa `torch` + bibliotecas CUDA (~6,5 GB no total) e baixa ~2,2 GB do `BAAI/bge-m3`, pesando em máquinas sem GPU e em ambientes enxutos. O modelo `gpahal/bge-m3-onnx-int8` expõe as mesmas três cabeças (dense, sparse e ColBERT) quantizado em int8 via ONNX Runtime na CPU (~0,65 GB no total: ~85 MB de runtime + ~560 MB do modelo, sem `torch`).
- **Decisão:**
  - `OnnxBGEM3Embedder` em `memory_engine/embeddings.py`, espelhando o pós-processamento de `BGEM3Embedder` (loteamento longest-first para minimizar padding, `batch_size=1` por padrão na CPU, metade das CPUs em `intra_op_num_threads` ou `COGNOIA_EMBED_THREADS`, corte e normalização L2 em `dim`, dedupe esparso pelo maior peso ignorando tokens especiais e `<= 0`, MaxSim no `rerank_colbert`).
  - `embedding_backend` em `CognoiaConfig` (`.cognoia/config.toml`): `"auto"` (padrão — prefere `FlagEmbedding` quando instalado e usa ONNX quando só ele está instalado, evitando trocar o espaço ao instalar `onnxruntime` ao lado de `torch`), `"onnx"` ou `"flagembedding"`. Escolha explícita que não está instalada resolve para `None` (não troca silenciosamente de backend).
  - Novo extra `[onnx]` em `pyproject.toml` (`onnxruntime`, `tokenizers`, `huggingface-hub`, `numpy`).
- **Isolamento de espaço vetorial:** vetores de backends/modelos diferentes não vivem no mesmo espaço. `vector_model_id` inclui backend e modelo ONNX (mantendo o formato `modelo\0dim` para `FlagEmbedding`), e `get_embedder` grava `vector_id` e `legacy_vector_id` no embedder. Quando o `vec_model` salvo em `meta` difere do atual (bancos antigos sem `vec_model` são assumidos como `FlagEmbedding`), `HybridRetriever._vectors_match` mantém a busca em modo lexical (FTS5) em vez de misturar espaços, e o próximo `index_repository` limpa todos os vetores (`clear_all_vectors`: `vec_sparse`, `vec_keys`, `vec_dense`, `vec_memory_dense`), marca `vec_pending:<branch> = "model-changed"` em todas as branches indexadas e re-codifica a branch atual e o backfill das memórias; as outras branches terminam ao serem indexadas.
- **Medido (hit@6 em 265 perguntas geradas por `cognoia eval generate` em 4 repositórios — Cognoia, leveldb, tokio, vue):** `[vec]` (`FlagEmbedding` + `torch`) acertou `163/265` (`61,5%`); `[onnx]` (`gpahal/bge-m3-onnx-int8`) acertou `157/265` (`59,2%`), com codificação 2 a 8× mais rápida na CPU e consulta em ~100 ms. A diferença se concentrou em `leveldb` (−3) e `Cognoia` (−3); em `tokio` e `vue` empataram.

  | Repositório (pasta, nós) | Perguntas | ONNX h1 / h6 | `FlagEmbedding` h1 / h6 | Codificar ONNX / Flag |
  |---|---|---|---|---|
  | Cognoia (todo) | 149 | — / 115 | — / 118 | — |
  | leveldb `db` (943) | 40 | 3 / 16 | 4 / 19 | 85 s / 666 s¹ |
  | tokio `tokio/src/sync` (919) | 40 | 5 / 12 | 4 / 12 | 80 s / 359 s |
  | vue `packages/runtime-dom` (684) | 36 | 5 / 14 | 5 / 14 | 51 s / 163 s |

  Vetores só na pasta avaliada; com rerank ColBERT, os mesmos h6. ¹ com outra indexação disputando a CPU. Conclusão: o ONNX diminui a instalação em ~10x com perda pequena, mas não nula; fica como extra para quem não tem GPU ou espaço.
- **Verificação:** `tests/test_onnx_backend.py` (preferência de `resolve_backend`, `vector_model_id`, erro quando `require_vec=True` sem backend, loteamento/normalização/sparse/ColBERT de `OnnxBGEM3Embedder` com runtime falso, round-trip de `embedding_backend` em `config.toml` e troca de backend entre branches com backfill de memórias em `index_repository`) e `tests/test_embedding_backend.py` (invariância ao `batch_size` e guarda de busca `HybridRetriever._vectors_match`).

### ADR-068 — Ingest de Repositórios Enormes: Commits em Blocos e FTS por Rowid
- **Origem:** o ingest do kernel do Linux (97 mil arquivos) falhou três vezes. A primeira foi um `RecursionError` em `_walk` (corrigido antes). Depois, 2h31 em série com uma única transação: o WAL chegou a 1,9 GB e uma queda jogou tudo fora. Por fim, ao medir um subconjunto (`fs/` + `drivers/gpu/drm/amd`, 5086 arquivos, 94 mil nós), apareceu o custo escondido: FTS5 não indexa colunas, então `DELETE FROM search_fts WHERE entity_id IN (...)` lê a tabela inteira (104 ms por arquivo com 94 mil linhas, ~2 s no kernel inteiro). Isso roda em todo arquivo reprocessado e em `clear_branch_structure` (`--full` por cima de um índice existente), de modo que retomar após uma queda ou atualizar com `sources update` depois de um `git pull` levava horas.
- **Decisão:**
  - `indexer.WRITE_CHUNK = 500`: o grafo é gravado em transações de 500 arquivos. `clear_index_state` é gravado antes do primeiro bloco, então uma queda no meio nunca deixa o índice com cara de completo e a próxima execução completa o índice (a ADR-070 fez essa retomada pular o que já foi gravado).
  - Tabela `search_fts_ids(rid, entity_type, entity_id)` com índice em `(entity_type, entity_id)`. `StoreBase.fts_insert`, `fts_delete` e `fts_update` vão direto ao rowid da linha. Todos os pontos que escreviam em `search_fts` (`code_store`, `memory_store`, `health`) passam por eles.
  - Compatibilidade: versões antigas escrevem no FTS sem o mapa. Como linhas novas sempre ganham rowid acima do último mapeado, `sync_fts_ids` (chamado em `initialize`) mapeia só `rowid > max(rid)`; num índice antigo, mapeia tudo de uma vez (0,17 s para 94 mil linhas). O DELETE filtra também por `entity_type`/`entity_id`, então um rowid reaproveitado por uma versão antiga não apaga a linha de outra entidade. `cognoia doctor --fix` reconstrói o mapa inteiro.
- **Medido** (subconjunto do kernel, 16 núcleos):
  - DELETE de 20 nós no FTS: 104 ms → 0,47 ms.
  - Reindexação incremental com 500 arquivos alterados: 82,9 s → 48,6 s.
  - `--full` por cima do índice existente: 144 s, contra 140 s num banco vazio (a limpeza deixou de custar).
  - Índice completo do zero: 140 s com extração paralela.
  - Extração de imports (`_collect_imports`, feita em paralelo pelo Antigravity e revisada aqui): percorre a árvore com um `TreeCursor`, ignora nós sem nome e pula subárvores cujo texto não contém o marcador de import da linguagem (`#include`, `import`, `use`...; PHP não é podado, e `import_spec_list` do Go é exceção). Os imports saem idênticos em ~40 mil arquivos de 16 linguagens (cognoia, leveldb, tokio, vue, excalidraw, redis, amostras de go/java/cs/kt/php/swift/scala, `.venv` e partes do kernel). Em 8,5 mil arquivos do kernel, 18 s → 0,4 s. Teste: `tests/test_collect_imports_perf.py`.
  - Cache de páginas do SQLite: o padrão de 2 MB não comporta os índices de um repositório grande, e cada INSERT relia páginas do SO. Com `PRAGMA cache_size = -65536` (64 MB por conexão, alocados conforme o uso), o índice completo do subconjunto caiu de 83 s para 72 s, e o tempo de sistema de 32 s para 5 s (medido depois da otimização de `_collect_imports`, por isso a base é 83 s e não 140 s). 256 MB ou `mmap_size` ganharam só mais 1 a 2 s; `synchronous = NORMAL` não mudou nada, porque são poucos commits.
- **Não é bug do Cognoia, mas fica registrado:** um script que chama `index_repository` sem `if __name__ == "__main__":` faz o forkserver reimportar o script em cada processo; o pool falha (cai para extração em série) e a cópia reimportada reindexa o mesmo banco. O comando `cognoia` não tem esse problema.
- **Pendente na época:** `vec_dense` (vec0) também apagava por `entity_id` varrendo a tabela; resolvido na ADR-069.
- **Verificação:** `tests/test_fts_ids.py` (uma linha de FTS por entidade após reindex, superseção e redação; linhas sem mapa são mapeadas ao abrir; rowid reaproveitado não apaga outra entidade) e `tests/test_parallel_index.py::test_graph_is_written_in_chunks_and_a_crash_resumes_without_rewriting` (antes `..._a_crash_trusts_no_hash`, ver ADR-070).

### ADR-069 — Vetores Densos por Rowid (`vec_dense_ids`)
- **Origem:** a pendência da ADR-068. O sqlite-vec (vec0) também não indexa as colunas de metadados, e `upsert_code_dense` apagava o vetor antigo com `DELETE FROM vec_dense WHERE entity_id = ?` a cada nó codificado. Medido com sqlite-vec 0.1.9: buscar uma entidade por `entity_id` leva 5 ms com 1670 vetores e 3,3 s com 1 milhão. Codificar uma pasta grande de uma fonte (`cognoia sources vec`, ADR-054) pagaria isso por símbolo, e o custo cresce com cada vetor já gravado.
- **Decisão:**
  - Tabela `vec_dense_ids(rid, entity_type, entity_id)` com índice em `(entity_type, entity_id)`, no mesmo modelo de `search_fts_ids`. `StoreBase.dense_insert`, `dense_get` e `dense_delete` encontram os rowids da entidade pelo mapa e leem ou apagam uma linha por vez com `rowid = ?`, conferindo `entity_type`/`entity_id` na própria linha.
  - Uma linha por vez porque, no vec0, só `rowid = ?` é busca pontual (0,02 ms com 1 milhão de linhas). `rowid IN (...)` e `rowid > N` também varrem a tabela (~200 ms com 1 milhão).
  - `upsert_code_dense`, `has_code_vectors`, `copy_code_vectors`, `drop_unkeyed_code_vectors`, `prune_orphan_code_vectors`, `clear_all_vectors`, `delete_file` e `clear_branch_structure` passam pelo mapa. A busca KNN (`search_code_dense`) não muda.
  - Compatibilidade: `sync_dense_ids` roda ao abrir o banco, depois de criar o vec0. Ele compara o último rowid mapeado com o maior rowid da tabela-sombra `vec_dense_rowids` (busca pontual; `max(rowid)` no vec0 varre) e só lê o vec0 quando há linhas novas escritas por uma versão antiga. Um rowid do mapa que aponta para outra entidade é corrigido em vez de apagado. Se o vec0 é recriado por mudança de `embedding_dim`, o mapa é esvaziado junto.
  - Os vetores de memória (`vec_memory_dense`) ficaram como estão: são centenas, não centenas de milhares.
- **Medido** (50 mil vetores de 1024 dimensões): 200 upserts em 0,4 s, contra ~40 s antes (~200 ms cada). Abrir o banco com o mapa em dia: 1 ms.
- **Verificação:** `tests/test_dense_ids.py`:
  - upsert, cópia, remoção e poda mantêm uma linha mapeada por entidade;
  - linhas gravadas sem o mapa são mapeadas ao abrir;
  - um rowid reaproveitado não apaga outra entidade;
  - mudar a dimensão esvazia o mapa.

### ADR-070 — Retomada Real e Índice de `code_nodes` por `file_id`
- **Origem:** dois problemas no ingest do kernel, achados ao testar a retomada da ADR-068:
  - **Varredura quadrática.** O único índice de `code_nodes` com `file_id` era `(branch, file_id)`. Tanto o `DELETE FROM code_nodes WHERE file_id = ?` de `replace_file_nodes` quanto a cascata de `files(id)` buscam só por `file_id`, então cada arquivo gravado lia a tabela inteira. Com 94 mil nós, só o `clear_branch_structure` de um `--full` levava 51 s. No kernel, o ingest caiu para ~470 arquivos/min com 600 mil nós, com o processo principal em 100% de um núcleo e mais tempo de sistema que de usuário.
  - **A "retomada" refazia tudo.** Uma queda deixa o índice sem `index_state`, e sem ele a ADR-068 não confiava em nenhum hash: a execução seguinte regravava todos os arquivos, inclusive os já gravados.
- **Decisão:**
  - `CREATE INDEX idx_nodes_file ON code_nodes(file_id)`. Como `structure.sql` roda a cada abertura, bancos antigos ganham o índice sozinhos (segundos, uma vez).
  - Retomada real: sem `index_state` e sem `--full`, um arquivo cujo hash gravado bate com o do disco não é regravado. Ele só é extraído de novo, no mesmo pool paralelo, para que suas arestas cruas e diretas entrem na resolução global do fim (as arestas são resolvidas só depois do último bloco, então uma queda não deixa nenhuma). Esses arquivos ficam fora do `relink`, porque todos são reextraídos. Se a versão do leitor de dados mudou, eles também ganham os `data_refs` novos, tirados da mesma extração. Antes da correção, ficavam fora do backfill e o índice gravava a versão nova com as referências antigas (achado na validação abaixo).
- **Medido** (subconjunto do kernel, 5086 arquivos, 94 mil nós):
  - `clear_branch_structure`: 51,4 s → 2,5 s.
  - `--full` por cima do índice existente: ~120 s → 30,3 s.
  - Queda real no meio da escrita (1499 arquivos gravados, 0 arestas, sem `index_state`), depois `cognoia index` sem `--full`: 3587 arquivos gravados, 1499 pulados, 27 s. O grafo final é idêntico ao de um índice completo (nós, arestas e FTS, comparados por hash).
  - Índice do zero: 72 s → 23 s, com o mesmo grafo.
- **Memória.** Com a escrita rápida, o pico passou a ser o fim da execução: 11,3 GB no kernel inteiro. Três coisas seguravam dados que não precisavam:
  - `compute_and_store_metrics` montava o grafo com `build_nx_graph` (nome, assinatura, caminho e linhas de cada nó; tipo, confiança e origem de cada aresta), e `to_undirected` copiava tudo de novo. Agora entram só os ids, na mesma ordem, então o Louvain (com semente) acha as mesmas comunidades. Verificado rodando a função antiga e a nova sobre o mesmo banco: graus e comunidades idênticos.
  - `indexed_nodes` guardava o `CodeNodeInput` inteiro, com o corpo, de todo símbolo, mesmo sem vetores. Agora são tuplas já cortadas no texto que vai para o encoder (`vector_candidates`, 1500 caracteres), e só quando os vetores estão ligados.
  - `resolve_raw_edges` e as métricas liam todos os nós e arestas com `fetchall`. Agora percorrem o cursor (`iter_all_nodes`, `iter_all_edges`; mesmas linhas e ordem).
- **Kernel do Linux inteiro** (79.320 arquivos indexáveis, 1,08 milhão de nós, 3,32 milhões de arestas, 16 núcleos, sem vetores):
  - antes desta ADR, não terminou: depois de 75 min estava em 52 mil arquivos e desacelerando;
  - só com o índice: 16 min 26 s, pico de 11,3 GB;
  - com o índice e a memória: 11 min 3 s, pico de 6,6 GB (gravar os arquivos ~5 min, resolver as arestas ~2 min, métricas ~2 min);
  - retomada depois de parar a execução antiga no meio: 7 min 36 s, com 52.499 arquivos pulados.
- **Pendente na época:** o pico restante (6,6 GB) era a resolução de arestas, que guarda todas as arestas cruas do repositório até o fim; reduzido na ADR-071.
- **Verificação:**
  - `tests/test_fts_ids.py::test_deleting_a_files_nodes_uses_an_index`: o plano do DELETE por `file_id` usa o índice e não varre.
  - `tests/test_parallel_index.py::test_graph_is_written_in_chunks_and_a_crash_resumes_without_rewriting`: depois de uma queda, os arquivos gravados são pulados e o grafo fica igual ao completo.
  - `tests/test_data_view.py::test_backfill_also_fills_files_resumed_after_a_crash`: leitor de dados novo e queda; a retomada preenche as referências dos arquivos pulados.
  - Validação com `kill -9` de verdade, comparando por hash os nós, as arestas e o FTS com um índice completo: idênticos em todos os casos.

    | Repositório | Linguagem | Morto em | Pulados / regravados na retomada |
    |---|---|---|---|
    | subconjunto do kernel | C | 1499 de 5086 arquivos gravados | 1499 / 3587 |
    | redis | C | 499 de 1572 | 499 / 1073 |
    | redis | C | arquivos completos, 0 arestas | 1572 / 0 |
    | tokio | Rust | 499 de 875 | 499 / 376 |
    | vue | TypeScript | arquivos completos, 0 arestas | 632 / 0 |

### ADR-071 — Arestas Cruas Compactas
- **Origem:** depois da ADR-070, o pico de memória no kernel (6,6 GB) vinha das arestas cruas (`RawEdgeRef`), guardadas de todos os arquivos até a resolução global do fim. Num subconjunto do kernel, 541 mil arestas cruas ocupavam 163 MB (~300 bytes cada). No kernel inteiro são milhões.
- **Decisão:**
  - `RawEdgeRef` e `CodeEdgeInput` viram `dataclass(slots=True)`: sem um `dict` por objeto.
  - `RawEdgeRef.__post_init__` passa por `sys.intern` o nome chamado, o arquivo, o receptor e o qualificador de tipo. São os mesmos poucos textos repetidos em milhares de arquivos (`kfree`, `printk`, ...).
  - `RawEdgeRef.__reduce__` reconstrói o objeto pelo construtor quando o resultado de um processo de extração chega ao processo principal. Assim o `intern` vale também ali, e o pickle leva só os valores, sem o nome dos campos.
  - `upsert_edges` monta o conjunto de ids existentes direto do cursor, sem `fetchall` de 1 milhão de linhas.
- **Rejeitado por ora:** resolver as arestas em blocos ou guardá-las numa tabela temporária. A resolução precisa de todos os nós e imports já gravados, e a mudança acima já tirou a maior parte do custo.
- **Medido:**
  - subconjunto do kernel: arestas cruas 163 MB → 77 MB, grafo idêntico (nós, arestas, FTS por hash);
  - subconjunto do kernel, índice completo: pico de RSS 610 MB → 500 MB, mesmo grafo;
  - kernel inteiro, do zero e sem vetores: 11 min 3 s / pico de 6,6 GB → 9 min 30 s / 5,6 GB, com os mesmos 1.076.220 nós e 3.323.608 arestas.
- **Verificação:** a suíte inteira (264 testes) passa. O pickle de `RawEdgeRef` devolve um objeto igual, com os nomes internados.

### ADR-072 — Memórias Compartilhadas entre Worktrees do Git
- **Origem:** avaliação do plano Blackboard.ai v0.4 (item 10-A). Com uma worktree por tarefa ou por agente, cada worktree tinha o seu `.cognoia/`: uma memória gravada numa não chegava aos agentes das outras, e as cópias de `memory.db` (binário) divergiam sem como mesclar.
- **Decisão:**
  - `main_worktree_root` descobre a worktree principal só lendo arquivos, sem processo `git`: numa worktree secundária, `.git` é um arquivo `gitdir: <comum>/worktrees/<nome>` e essa pasta tem um `commondir`. Submódulo (sem `commondir`) e repositório bare não contam.
  - `shared_data_dir` devolve o `.cognoia/` da principal; `memory.db` (com os vetores das memórias, `vec_memory_dense`) e `trust.json` passam a morar lá. Uma memória aprovada numa worktree vale em todas.
  - Grafo, `structure.db`, `config.toml` e o estado da sessão continuam por worktree, porque cada uma está numa branch. O staleness não se mistura: os ids dos nós levam a branch, como já acontecia ao trocar de branch num checkout só.
  - O índice de texto das memórias fica em `structure.db`, que é de cada worktree. `CognoiaDB.initialize` chama `sync_memory_search`, que acrescenta as memórias que faltam e tira as órfãs comparando ids pelo mapa indexado `search_fts_ids`. Sem diferença, custa duas consultas pequenas. Isso também cobre o `memory.db` trocado por um `git pull` no modo equipe, que antes só era corrigido por `cognoia doctor --fix`.
  - Volta ao `.cognoia/` próprio quando a principal nunca rodou `cognoia init` ou quando o `config.toml` da worktree tem `worktree_shared_memory = false`. Fontes externas (`register_data_dir`) não são afetadas.
- **Rejeitado:** apontar `memory.db` para um caminho absoluto configurável (frágil entre máquinas); sincronizar por exportação/importação de pedaços no início e no fim de cada tarefa (o plano sugeria como provisório; com o banco comum é desnecessário).
- **Verificação:** [tests/test_worktree_shared_memory.py](tests/test_worktree_shared_memory.py) com `git worktree add` real (dentro e fora do projeto; memória gravada na worktree, achada e confiável na principal; opção desligada; principal sem `init`) e `test_open_syncs_memory_rows_with_memory_db` em [tests/test_fts_ids.py](tests/test_fts_ids.py). Neste repositório, uma worktree nova (sem índice) achou pela busca a memória gravada na principal, por `fts5+dense`. Suíte: 275 testes.

### ADR-073 — Questboard: Missões entre Agentes
- **Origem:** o usuário quer um quadro de missões compartilhado: um agente principal (ou a pessoa) distribui missões, os outros pegam, entregam e revisam, e mais tarde um agente local sem interface executa as missões marcadas `local`. O plano Blackboard.ai v0.4 deixava tarefas fora do Cognoia (Beads/Agent Mail); como o autor do Cognoia é o próprio usuário, o quadro entra aqui, sem dependências externas.
- **Decisão:**
  - `quests.db` próprio em `shared_data_dir` (ADR-072): o mesmo quadro para todas as worktrees e agentes da máquina. Fica fora do `memory.db`, que pode ir para o Git e é conhecimento durável; o quadro é coordenação, muda a cada minuto e entra no `.gitignore`.
  - Ciclo `open → claimed → review → done`, com `blocked` e `cancelled`. Cada transição é um `UPDATE … WHERE <estado ainda vale>` dentro de `BEGIN IMMEDIATE`: com seis conexões disputando a mesma missão, uma ganha e cinco recebem erro.
  - Regras aplicadas pelo código, não por convenção: só quem pegou entrega; ninguém aprova nem rejeita o próprio trabalho; o lease é de 2 h, renovado por `note`, e uma missão esquecida volta ao quadro; na 3ª rejeição a missão fica `blocked` para uma pessoa; cancelar é de quem postou ou de `human`; título, corpo, critérios e resultado passam por `ensure_no_secrets`.
  - Identidade: `COGNOIA_AGENT`, senão o `client_info.name` do handshake MCP, senão `human` (CLI, com `--as`). `quest_roles` no `config.toml` liga um agente a um papel; `to` aceita agente, papel, `local` ou vazio.
  - Uma única tool MCP `quest(action=…)`, com 927 caracteres de esquema (teto em `test_context_budget.py`). Ela só é registrada quando o quadro existe ou com `questboard = true`, para não custar contexto a quem trabalha com um agente só.
- **Rejeitado:** guardar as missões como memórias (a injeção automática ficaria poluída e gravar no mesmo tópico substitui sem aviso, o próprio plano aponta isso); uma tool por ação (cerca de 10 esquemas); adotar Beads ou Agent Mail agora (dependências e daemon para um problema que cabe numa tabela).
- **Próximo:** executor local (`cognoia quest run`): pega missões `to=local`, cria a worktree `quest/Q-NNN`, roda um agente CLI headless com a missão e o contexto do grafo e entrega para revisão com o diff e os testes.
- **Verificação:** [tests/test_quests.py](tests/test_quests.py): ciclo e regras de dono, rejeições até `blocked`, lease vencido, corrida de 6 threads, segredos e direito de cancelar, quadro visto de outra worktree, tool só com quadro e papel pelo `COGNOIA_AGENT`, nome do cliente MCP como autor (cliente FastMCP real) e CLI de ponta a ponta. Suíte: 285 testes.

### ADR-074 — Executor Local de Missões (`cognoia quest run`)
- **Origem:** o usuário quer delegar pelo quadro (ADR-073) a um agente com modelo local. Na conversa, o usuário escolheu entre duas opções: um agente CLI headless ou um laço próprio do Cognoia falando direto com o modelo. Ficou com o agente CLI: Qwen Code, opencode e aider já editam arquivos, rodam comandos e se recuperam de erro, e reescrever isso aqui seria pior.
- **Decisão:**
  - **Missões atendidas:** o executor só pega missões postadas `to = local` (ou o `--to` que receber), nunca as sem destino. Delegar a um modelo local é um ato explícito de quem posta.
  - **Isolamento:** uma worktree por missão, em `.cognoia/worktrees/Q-NNN` no branch `quest/Q-NNN`, criada a partir do HEAD do checkout principal. A pasta tem um `.gitignore` com `*`, então não aparece no `git status` do usuário. Uma missão rejeitada é refeita na mesma worktree, por cima da tentativa anterior, com as notas de rejeição no texto da missão.
  - **Agente:** o comando vem de `quest_agent_cmd` (ou `--agent`). `{prompt}` vira um argumento, `{prompt_file}` vira um caminho; sem nenhum dos dois, o texto vai pela entrada padrão. O agente roda com `COGNOIA_AGENT` e `COGNOIA_QUEST` no ambiente e com o limite de `quest_timeout_min`. O lease é pedido com pelo menos o dobro desse tempo e renovado no início da execução.
  - **Contexto:** `fast_prompt_recall` no grafo do checkout principal (código e memórias confiáveis), marcado como dado de referência. Sem índice, a missão roda sem esse contexto.
  - **Entrega:**
    - commit do que o agente deixou, com a identidade `cognoia-quest` e sem os caches e arquivos de segredo comuns (`NEVER_COMMIT`), mesmo num repositório sem `.gitignore`;
    - roda `quest_test_cmd`;
    - `submit` com o diffstat desde a base, o resultado e o fim da saída dos testes, o fim da resposta do agente e os comandos para revisar e mesclar, passando por `redact_secrets`.
  - **Sem mudança:** se o agente não mudou nada, a missão fica `blocked`. Reenviar faria o modelo girar em falso.
  - **Revisão:** nada é mesclado sozinho. Revisar, mesclar e limpar (`cognoia quest clean --delete-branch`) é de quem revisa.
- **Rejeitado:**
  - laço próprio com chamadas de ferramenta via API do Ollama/OpenAI (duplica o que os agentes CLI fazem);
  - rodar no checkout do usuário com `git stash` (mistura o trabalho do agente com o da pessoa);
  - aprovar sozinho quando os testes passam (quem revisa existe justamente para o que os testes não pegam).
- **Limite conhecido:** a worktree isola o Git, não a máquina. Com `--yolo` o agente executa comandos com as permissões do usuário; a sandbox fica com o agente (`qwen --sandbox`). O README avisa.
- **Verificação:**
  - [tests/test_quest_runner.py](tests/test_quest_runner.py) cobre:
    - missão feita na sua worktree, com o checkout principal intocado, só o arquivo da missão no commit (sem `__pycache__` e `.env`) e missão de outro destino ignorada;
    - rejeição refeita no mesmo branch com a nota, com os testes falhando no resultado;
    - agente sem mudança bloqueia a missão;
    - os três modos de passar o texto da missão (argumento, arquivo, entrada padrão);
    - `run` e `clean` pela CLI.
  - Teste real: Qwen Code com `qwen3.5-4b-32k` no Ollama corrigiu `add()` em 4,9 min, os testes passaram e a missão foi para `review`. Foi esse teste que mostrou o `__pycache__` entrando no commit, o que levou ao `NEVER_COMMIT`.

- **Adendo (2026-12-17), janela de contexto:** a primeira missão real com `qwen3.5-4b-32k` (Q-001, uma linha a mudar) passou 22 min sem alterar nada. Uma janela de 32k divide espaço entre o prompt de sistema do agente CLI, as ferramentas, os arquivos lidos e as saídas de comando. Criado `quest_context_tokens` (ou `--context`), opcional porque depende do modelo. Com ele, o texto da missão ganha uma seção "Context budget":
  - o tamanho da janela;
  - o tamanho de cada arquivo-alvo;
  - "ler em fatias" para arquivos acima de 1/8 da janela;
  - cortar saídas longas e não rodar a suíte, que o executor roda depois.

  Com janela de até 32k, o contexto do grafo cai para 3 itens. Teste: `test_prompt_respects_the_models_context_window`.
- **Adendo (2026-12-18), a causa real do travamento:** a janela não era o gargalo. Pelos chats do qwen-code (`~/.qwen/projects/<cwd>/chats/*.jsonl`, eventos `api_response`/`api_error`), o problema era outro:
  - o primeiro pedido já tinha 14.672 tokens de instruções, extensões e catálogo de memória do próprio CLI;
  - a leitura a ~137 tokens/s dava 107 s até o primeiro token;
  - o cache de prefixo não era reaproveitado, então cada turno relia tudo;
  - depois de ler o arquivo inteiro (~20k), todo pedido estourava o tempo limite interno do qwen-code (483 s) e era repetido até os 30 min.

  Com `--safe-mode`, a mesma missão terminou certa em 4,2 min: 7 turnos, de 13,1k a 15,4k tokens de entrada, com o primeiro token em 1 a 2 s a partir do segundo turno. O ganho veio do cache de prefixo voltar a ser reaproveitado, não de um pedido menor. O qwen-code avisa que ignora `--core-tools` em safe mode. O comando recomendado no README e no `.cognoia/config.toml` passou a incluir `--safe-mode`.

  No mesmo episódio, a saída do agente se perdia no tempo esgotado (`capture_output` não devolve o parcial), e os filhos `node` do qwen-code continuavam ocupando o modelo. Agora `_run` grava a saída em `.cognoia/worktrees/Q-NNN.log` à medida que sai, roda o agente numa sessão própria e mata o grupo de processos no timeout. As notas de bloqueio e de resultado apontam para o log. Teste: `test_agent_output_survives_a_timeout_and_its_children_are_killed`.

  Ambiente dos testes da missão: o executor passava `COGNOIA_AGENT=local` também para o `quest_test_cmd`. Com isso, os passos "como humano" dos testes do próprio Cognoia agiam como `local`, e `test_cli_round_trip` falhava em toda missão. Agora os testes rodam sem `COGNOIA_AGENT`/`COGNOIA_QUEST` (teste: `test_tests_do_not_run_as_the_agent`). Numa worktree, `uv run` cria um `.venv` novo sem as extras, ou seja, sem pytest. Por isso, o `quest_test_cmd` deste repositório usa o `.venv` principal com `PYTHONPATH=src`.

### ADR-075 — Autor das Memórias e Revisão por Agente
- **Origem:** item 10-B do plano Blackboard.ai v0.4. Com vários agentes gravando no mesmo `memory.db` (ADR-072), incluindo um modelo local pequeno (ADR-074), dava para saber quando e em qual branch uma memória foi gravada, mas não quem a gravou. Também não havia como exigir revisão humana das memórias de um agente específico.
- **Decisão:**
  - Nova coluna `memories.author`, com migração aditiva. O valor vem de `COGNOIA_AGENT` ou, sem ele, do `client_info.name` do handshake MCP (o mesmo `_client_name` do questboard). Sem nenhum dos dois, fica NULL, ou seja, desconhecido. Não se grava `human`: a CLI também é usada por agentes pelo shell, e o rótulo seria falso.
  - Exportação (`memories.jsonl` e chunks): `author` só aparece quando existe. Assim as memórias antigas mantêm os mesmos bytes e a mesma impressão digital, e o próximo `export --chunks` não reescreve tudo. A importação preserva o autor.
  - O autor aparece no `inspect_context` de uma memória, no `history` e no `cognoia memory review`. Na busca ele não aparece: cada linha de resultado tem custo de contexto.
  - `review_memories_from = [...]` no config. As memórias desses agentes não entram no `trust.json` ao nascer e seguem o caminho das memórias de fora da máquina (ADR-020): ficam retidas até `cognoia memory verify`. O padrão é uma lista vazia, ou seja, opt-in. Neste repositório o valor é `["local"]`, o executor de missões.
  - Linha `QUESTS:` no SessionStart: missões do agente, missões que ele pode pegar, quantas esperam revisão e quantas estão bloqueadas. Só aparece se o quadro existe e tem algo vivo. Ler o quadro nunca o cria.
- **Rejeitado:**
  - autor como texto no corpo da memória (entraria na busca e no hash de confiança);
  - desconfiar por padrão de qualquer agente que não seja o principal (a maioria dos usuários tem um só agente, e cada memória viraria trabalho de revisão).
- **Verificação:**
  - [tests/test_memory_author.py](tests/test_memory_author.py) cobre:
    - o autor via `COGNOIA_AGENT` pela CLI, e ausente sem ele;
    - a retenção e aprovação de um agente listado;
    - o autor vindo do nome do cliente MCP, com um cliente FastMCP real;
    - a exportação sem `author` para memórias sem autor, e a ida e volta preservando o autor quando ele existe.
  - `test_session_start_shows_what_waits_on_the_board` em [tests/test_quests.py](tests/test_quests.py).

### ADR-076 — Escrita Concorrente: Teste de Estresse e Duas Correções na Atualização do Grafo
- **Origem:** item 10-C do plano Blackboard.ai v0.4. Com memórias compartilhadas entre worktrees (ADR-072), o questboard (ADR-073) e o executor local (ADR-074), vários processos escrevem nos mesmos bancos ao mesmo tempo. Faltava medir isso.
- **Teste:** [benchmarks/concurrency/stress.py](benchmarks/concurrency/stress.py). Cada agente é um processo do sistema, como um servidor MCP por agente. Por um tempo fixo, cada um sorteia uma operação:
  - gravar memória;
  - editar o próprio arquivo e logo em seguida buscar o símbolo novo;
  - buscar e inspecionar;
  - hooks SessionStart e de prompt;
  - postar, pegar, entregar e aprovar missões.

  No fim, o teste confere quatro coisas: nenhuma memória perdida; todas encontráveis em todas as checkouts; nenhuma missão com dois donos; `session_state.json` válido.
- **O que o teste achou:** a primeira rodada com a checagem de "editei, logo enxergo" falhou em cerca de 3% das edições, até com um agente só. Eram duas causas:
  1. **Indexador do hook rodando.** Enquanto o `index --diff` disparado por um commit ou checkout roda, a atualização da consulta se afasta de propósito (ADR-035) e marca os arquivos editados como `stale`. Só que a nota só aparecia quando algum resultado vinha de um arquivo `stale`. Um símbolo recém-escrito, ainda fora do grafo, dava um MISS sem aviso, e o agente concluía que o símbolo não existe. Agora `query_brain`, e `inspect_context` quando não acha o alvo, devolvem `pending`: até 10 arquivos editados que a resposta não cobre, com uma nota dizendo para lê-los direto.
  2. **Atualização perdida entre agentes.** Cada consulta reindexa todos os arquivos sujos da checkout, não só os do próprio agente. O agente B lia o arquivo de A; A reescrevia e gravava a versão nova; B gravava a versão velha por cima. A busca seguinte de A não achava o que A acabara de escrever (a consulta depois disso corrigia). Agora `store_items` abre a transação com `BEGIN IMMEDIATE`, lê o mapa de arquivos já com a trava, e não grava um arquivo cujo hash no disco mudou desde a leitura. Esse arquivo vira `stale` nesta resposta. Quem o escreveu faz a própria atualização depois de escrever, espera a trava e grava a versão atual.
- **Também:** `_save_session_state` agora escreve um arquivo temporário por processo e o troca com `os.replace`. Um leitor que achasse o arquivo pela metade zeraria a deduplicação de todas as sessões.
- **Números** (Linux, 30 s cada rodada, depois das correções):

  | Rodada | Operações | Falhas | p95 memória | p95 editar+buscar | p95 busca | p95 hooks | p95 missão |
  |---|---|---|---|---|---|---|---|
  | 10 agentes, checkout única, antes das correções | 13.283 | 107 | 21,7 ms | 22,4 ms | 52,1 ms | 130 ms | 1,9 ms |
  | 10 agentes, checkout única (3 rodadas) | 9.262 a 10.079 | 0 | 43 a 44 ms | 45 a 49 ms | 86 a 94 ms | 141 a 159 ms | 2,6 a 3,0 ms |
  | 5 agentes, 2 worktrees (com o executor local rodando ao lado) | 5.937 | 0 | 33,5 ms | 30,6 ms | 53,3 ms | 104 ms | 5,7 ms |

  Em todas as rodadas: nenhuma memória perdida, todas encontráveis em cada checkout, nenhuma missão inconsistente ou com dois donos, e `session_state.json` válido.
- **Custo aceito:** com 10 agentes editando na mesma checkout, o p95 de escrita mais ou menos dobrou, porque as atualizações agora passam uma de cada vez pela trava de escrita. Antes elas corriam em paralelo e às vezes gravavam conteúdo velho. Em uso normal, com um ou dois agentes por checkout, a diferença some.
- **Rejeitado:**
  - cada agente reindexar só os arquivos que ele editou (o Cognoia não sabe quem editou o quê, e o grafo tem de refletir a checkout inteira);
  - tentar de novo dentro da consulta até o arquivo estabilizar (esconde a corrida em vez de impedi-la).
- **Verificação:**
  - em [tests/test_live_refresh.py](tests/test_live_refresh.py):
    - `test_refresh_never_stores_content_older_than_the_disk`;
    - `test_new_symbol_in_a_deferred_file_is_not_a_silent_miss`;
  - [tests/test_concurrency.py](tests/test_concurrency.py): versão curta do estresse (3 agentes, 1 worktree, 4 s) e a troca atômica do `session_state`.

### ADR-077 — Vários Executores no Questboard (Codex) e Aba Questboard no Viewer

- **Data:** 2026-12-19
- **Decisão (executores):**
  - `[quest_agents.<nome>]` no `config.toml` (`cmd`, `context_tokens`, `model`). `cognoia quest run --to <nome>` usa essa entrada no lugar de `quest_agent_cmd`. Sem entrada, vale o comando global.
  - `context_tokens` da entrada **não herda** `quest_context_tokens`: a janela de 32k do modelo local apertaria à toa um Codex de janela grande.
  - Codex: `codex exec --sandbox workspace-write -c 'approval_policy="never"' --skip-git-repo-check -m gpt-6-luna -`.
    - Sem `approval_policy="never"`, o `exec` herda `on-request` e recusa na hora qualquer pedido de aprovação, porque não há quem aprove.
    - O sandbox `workspace-write` limita a escrita à worktree da missão.
    - O `-` faz ler a missão pela entrada padrão.
  - O executor grava na nota de início o programa e o modelo: `runner: agent started in quest/Q-012 (agent codex, model gpt-6-luna)`. O modelo vem de `-m`/`--model` no comando ou do campo `model`. `agent_of_note` lê a nota de volta.
- **Decisão (viewer):**
  - aba Questboard, servida por `/api/quests` ([src/cognoia/viewer/quest_view.py](src/cognoia/viewer/quest_view.py)) e [quests.js](src/cognoia/viewer/static/quests.js);
  - colunas por estado e linhas por área. A área sai dos alvos com o mesmo `path_role` da aba Arquitetura (ADR-060), mais documentação (`.md`, `.rst`, `.txt`, `.adoc`), integração (alvos em mais de uma área) e geral (sem alvo). Não há rótulo de área na missão: os alvos já dizem onde ela mexe, e um campo a mais seria mais uma coisa para o agente que posta esquecer;
  - cartões com responsável e modelo. Missões anteriores à nota com modelo mostram o modelo atual do config para aquele agente, em itálico e marcado como suposição;
  - agentes em ação, histórico dos 60 últimos eventos (na ordem de inserção, porque eventos no mesmo segundo ficavam fora de ordem quando ordenados pelo horário) e detalhes com a linha do tempo;
  - atualização a cada 10 s só com a aba visível;
  - olhar o quadro não cria o `quests.db`.
- **Rejeitado:**
  - deixar a área como campo livre na missão;
  - embutir o quadro no HTML exportado (é um retrato que envelhece na hora);
  - descobrir o modelo do Codex lendo o cabeçalho do log (frágil; o `-m` explícito diz a verdade).
- **Verificação:**
  - [tests/test_quest_runner.py](tests/test_quest_runner.py): `test_named_agent_takes_quests_posted_to_it`, `test_model_of_reads_the_model_flag`;
  - [tests/test_quest_view.py](tests/test_quest_view.py): áreas, agente e modelo, suposição do config, histórico, rota e aba;
  - teste real: o Codex fez a Q-012 (anotação de tipo em `mcp_server.py`) em 0,3 min, com a suíte passando; revisada, aprovada e mesclada;
  - aba conferida no Chromium (capturas com e sem separação por área e com o painel de detalhes).

---

### ADR-078 — Embedder ONNX Compatível com `tokenizers` 0.x e 1.x

- **Data:** 2026-12-19
- **Problema:** o `tokenizers` 1.0 mudou a API. `Tokenizer` deixou de codificar: `encode_batch`, `token_to_id`, `no_padding` e `enable_truncation` saíram dele. A codificação passou para o `CompiledTokenizer` devolvido por `Tokenizer.compile()`, com padding e truncamento por chamada (`encode_batch(textos, padding=None, truncation=Truncation(max_length=n))`). Com 1.x instalado, o `OnnxBGEM3Embedder` quebrava.
- **Decisão:** `_TokenizerAdapter` em `memory_engine/embeddings.py` detecta a API (`hasattr(tok, "encode_batch")`) e expõe só `token_to_id` e `encode_ids(textos, max_length)`. A dependência fica `tokenizers>=0.19.0`, sem teto.
- **Rejeitado:** fixar `tokenizers<1`. Numa biblioteca, um teto obriga o ambiente inteiro a ficar em 0.x e gera conflito de resolução nos apps que já precisam de 1.x (transformers novos etc.).
- **Verificação:** com o `tokenizer.json` real do `gpahal/bge-m3-onnx-int8`, 0.23.3 e 1.0.0 deram ids idênticos, inclusive truncados. `tests/test_tokenizer_adapter.py` cobre as duas APIs com módulos falsos.
`tests/test_tokenizer_adapter.py` cobre as duas APIs com módulos falsos.
- **Prevenção:** `.github/workflows/deps-upgrade.yml` roda toda semana `uv lock --upgrade` e os testes em Python 3.11 e 3.13, sem o extra `[vec]` (torch). Não faz commit de nada: só avisa quando uma versão nova de alguma dependência quebra o Cognoia. Não atualizamos dependências sozinhos no ambiente do usuário, porque isso quebraria outros apps.

### ADR-079 — Roo Code e Cline Recebem Missões pelo MCP

- **Data:** 2026-12-19
- **Decisão:** `cognoia setup roo` escreve `.roo/rules/cognoia.md` (regras do Cognoia + fluxo das missões) e `.roo/mcp.json` (servidor `cognoia` com `env.COGNOIA_AGENT=roo` e `alwaysAllow` para `query_brain`, `inspect_context` e `quest`).
- **Por quê:** o Roo Code é uma extensão sem modo sem interface, então o `cognoia quest run` não consegue chamá-lo como faz com o Codex. Ele pega as missões no chat pela ferramenta MCP `quest`. O `COGNOIA_AGENT=roo` dá a ele um nome fixo no quadro, e assim `quest post --to roo` chega nele.
- **Cline:** `cognoia setup cline` escreve `.clinerules/cognoia.md`. O MCP do Cline só existe no arquivo global `~/.cline/data/settings/cline_mcp_settings.json`, então cada projeto ganha nele uma chave `cognoia-<pasta>` (com `env.COGNOIA_AGENT=cline` e `autoApprove`), e as entradas `cognoia*` que servem o mesmo projeto são substituídas. Se o Cline nunca rodou (a pasta de settings não existe) ou se o JSON estiver inválido, o arquivo global não é tocado. O `uninstall` remove só as entradas deste projeto. Nos testes, `COGNOIA_CLINE_MCP_CONFIG` aponta para um arquivo temporário.
- **Guia:** os READMEs ganharam um "Guia de comandos" com instalação, ativação, setup por agente, atualização e delegação.
- **Viewer:** a barra lateral da aba Questboard lista os agentes disponíveis (`available_agents`): os executores da config, os agentes de chat dos setups (pelo nome com que agem no quadro, `CHAT_AGENTS`) e quem já pegou missão. Cada um vem com o tipo, o modelo, a fila (missões abertas `--to` o nome ou o papel) e a última ação; os detalhes aparecem num balão ao passar o mouse.
- **Fluxo:** claim → worktree própria `.cognoia/worktrees/Q-NNN` na branch `quest/Q-NNN` → testes → commit → submit com a branch. Revisão e merge ficam com outro agente ou com a pessoa.

### ADR-080 — Missão para Vários Destinatários e Chats com Nome Fixo no Quadro

- **Data:** 2026-12-19
- **Decisão:** o `to` de uma missão aceita vários nomes separados por vírgula (`--to local-27b,local-9b`), guardados normalizados. `may_take` aceita o agente se o nome dele ou o papel dele (`[quest_roles]`) estiver na lista; o executor procura o seu `--to` na lista. `quest run` escolhe o comando por `[quest_agents.<--as>]` antes de `[quest_agents.<--to>]`, então `--as local-9b --to local` roda o modelo do `local-9b` nas missões do papel `local`.
- **Por quê:** o usuário tem vários modelos no Ollama e quer oferecer uma missão a mais de um. A lista é a forma mais simples. Escolher o modelo pela VRAM livre ou pelo que o Ollama tem carregado foi descartado: complexo, e numa GPU de 6 GB só cabe um modelo médio por vez, então rodar vários juntos não ganha nada.
- **Chats:** o chat do Qwen agia como `qwen-code` e o do Codex como `codex-mcp-client` (nome do cliente MCP), por isso não viam as missões `--to local` / `--to codex`. Agora `cognoia setup codex` e `cognoia setup qwen` gravam `COGNOIA_AGENT=codex` / `qwen` no MCP, e o `config.toml` deste repositório liga `qwen` → `local` e `codex-mcp-client` → `codex` em `[quest_roles]` para instalações antigas.

### ADR-081 — Continue Recebe Missões pelo Chat (`cognoia setup continue`)

- **Data:** 2026-12-20
- **Decisão:** `cognoia setup continue` grava `.continue/rules/cognoia.md` (regra com `alwaysApply: true`, a skill e o fluxo das missões, como no Roo) e `.continue/mcpServers/cognoia.yaml`, um bloco MCP só nosso com `COGNOIA_AGENT=continue`. O `uninstall` apaga os dois arquivos e deixa os outros blocos do usuário.
- **Por quê:** o Continue lê cada arquivo de `.continue/mcpServers/` como um servidor MCP, então um arquivo próprio evita mesclar YAML do usuário. O YAML é escrito à mão com strings JSON (válidas em YAML), sem nova dependência; caminhos com espaço ou `:` passam. O caminho absoluto da máquina vai para `LOCAL_AGENT_FILES`, como o `.roo/mcp.json`.
- **Limite:** as tools MCP do Continue só aparecem no modo Agent. O CLI do Continue (`cn -p`) roda sem interface e poderia virar um executor de `[quest_agents]`; não foi ligado agora.

### ADR-082 — Pacotes por Domínio: `quests/` e `cli/`

- **Data:** 2026-12-21
- **Contexto:** um modelo de pastas para projetos de IA generativa que circula em redes sociais (`config/`, `src/llm/`, `src/prompt_engineering/`, `src/utils/`, `src/handlers/`, `data/`, `notebooks/`) foi avaliado e **rejeitado**. Ele serve a um app que chama APIs de LLM, e o Cognoia é uma ferramenta local (grafo + memória + MCP) que não chama nenhuma. Ele separa por tipo técnico, e o Cognoia já separa por domínio (`ast_engine/`, `memory_engine/`, `storage/`, `git_bridge/`, `agents/`, `viewer/`). O empacotamento atual (src-layout, `pyproject.toml`, `uv.lock`) também é mais moderno que o `requirements.txt` + `setup.py` do modelo.
- **Decisão 1 — `quests/`:** a avaliação encontrou dois pontos em que o código não seguia o próprio padrão. O primeiro: os três módulos do questboard estavam soltos na raiz do pacote e viraram o pacote `quests/`:
  - `quests.py` → `quests/board.py` (regras, banco, `quest_action` da tool MCP);
  - `quest_cli.py` → `quests/cli.py` (`cognoia quest ...`);
  - `quest_runner.py` → `quests/runner.py` (`cognoia quest run`).
- **Sem reexportação:** `quests/__init__.py` só documenta o pacote. Os imports apontam para o módulo que define o nome (`from cognoia.quests.board import QuestBoard`), então importar o quadro não carrega o runner nem o Typer. Quem importava `cognoia.quests`, `cognoia.quest_cli` ou `cognoia.quest_runner` foi atualizado (agentes, viewer, testes, benchmark de concorrência).
- **Decisão 2 — `cli/`:** o segundo ponto era o `cli.py`, com 1516 linhas, de longe o maior arquivo, misturando todas as áreas da linha de comando. Virou o pacote `cli/`, um módulo por área:
  - `_common.py`: o `app` raiz, o `console`, as opções `RepoPathOption`/`SourceOption` e `resolve_root` (antes `_resolve_root`; o nome perdeu o `_` porque agora é usado por outros módulos, inclusive `quests/cli.py`). Não importa nenhum módulo de comando, então não há ciclo;
  - `project.py`: `init`, `index`, `stats`, `doctor`, `hooks git ...`, `uninstall` (e `BACKUP_FILE`);
  - `sources.py`: `ingest`, `sources ...`;
  - `explore.py`: `query`, `digest`, `view`, `diagram`, `impact`, `tour`;
  - `memory.py`: `remember`, `stale`, `memory ...`, `sync ...`;
  - `agents.py`: `setup`, `mcp`, `hook`;
  - `evaluation.py`: `eval ...` (não `eval.py`, para não esconder a função embutida).
- **Entrada:** `cognoia = "cognoia.cli:app"` no `pyproject.toml` continua valendo: `cli/__init__.py` importa os módulos (o que registra os comandos), pendura os subgrupos e exporta só `app`. `python -m cognoia.cli` funciona por `cli/__main__.py`. O corpo de cada comando foi recortado do arquivo original sem mudança; só o nome `_resolve_root` mudou.
- **Ordem do `--help`:** a ordem de importação em `cli/__init__.py` é a ordem dos comandos na ajuda, por isso o isort fica desligado naquela linha. Os comandos aparecem agrupados por área (projeto, fontes, exploração, memórias, agentes) em vez da ordem histórica de criação; o conjunto de comandos e subgrupos é idêntico ao de antes (comparado com o master).
- **Testes que trocam funções por caminho:** como cada função agora é importada pelo módulo que a usa, o `conftest.py` troca `get_embedder` em `cognoia.cli.explore`, `cognoia.cli.memory` e `cognoia.cli.evaluation` (antes `cognoia.cli`) e `_install_git_hooks_quietly` em `cognoia.cli.project`; `test_missing_backend.py` troca `resolve_backend` em `cognoia.cli.project`. Um módulo novo que importe `get_embedder` precisa entrar nessa lista, senão os testes carregam o modelo de verdade (aviso que já estava no `conftest.py`).
- **Rejeitado:** reexportar tudo em `cli/__init__.py` para manter `from cognoia.cli import BACKUP_FILE`. Isso esconderia de onde vem cada nome e faria qualquer patch de teste em `cognoia.cli.X` não ter efeito (o comando usa a referência do próprio módulo).
- **Histórico:** os arquivos foram movidos com `git mv`; `git log --follow src/cognoia/quests/board.py` mostra o histórico de antes. O `cli.py` foi dividido, e nenhuma parte guarda metade do original, então o Git não liga o histórico sozinho: use `git log -- src/cognoia/cli.py` (o caminho antigo). Memórias ancoradas nos caminhos antigos ficam `stale`/`needs_review` na próxima indexação e são revalidadas como de costume.
- **Verificação:** suíte completa (319 testes) e `ruff check` sem erros, antes e depois de cada passo; `cognoia --help` lista os mesmos 23 comandos e grupos do master; `python -m cognoia.cli quest --help` e `cognoia doctor --health` rodam. O `benchmarks/agentic/tasks.example.toml` passou a citar `cli/agents.py` e `cli/memory.py`.

### ADR-083 — Git Hooks em `core.hooksPath` e Aviso Quando o Git Não Vai Rodá-los

- **Data:** 2026-12-21
- **Problema:** neste projeto, num disco exFAT (`fmask=0133`), os Git hooks do Cognoia nunca rodaram. O exFAT não guarda o bit de execução: o `chmod` do `install_git_hooks` não dá erro, mas também não tem efeito, e o Git pula hook não executável sem avisar (só um `hint` quando `advice.ignoredHook` está ligado). Mesmo assim, `cognoia hooks git install` dizia "Installed 3 git hooks" e o `init` mostrava "the index updates by itself". O índice só se atualizava com `cognoia index` à mão. Além disso, o Cognoia escrevia sempre em `.git/hooks` e ignorava o `core.hooksPath`, então a saída normal (apontar o Git para uma pasta em outro disco) também não funcionava.
- **Decisão:**
  - `git_bridge/hooks.py`: `_resolve_hooks_dir` usa `core.hooksPath` quando está definido (com `~` expandido; um caminho relativo parte da raiz da árvore de trabalho, como no Git). Sem ele, continua `.git/hooks`. `install` e `uninstall` usam a mesma pasta.
  - `not_executable(paths)` devolve os hooks que o Git vai pular (`os.access(..., X_OK)`), e `NOEXEC_HINT` explica a saída.
  - `cognoia hooks git install` mostra onde escreveu e, se os hooks não forem executáveis, avisa e sai com 1.
  - `cognoia init` não diz mais "installed" nesse caso. O checklist ganha `git_hooks_problem`, que mostra "Git hooks installed but not executable" com a dica.
- **Nesta máquina:** `git config core.hooksPath ~/.local/share/cognoia/hooks/cognoia` (ext4) e os hooks reinstalados lá. O venv do projeto também não funciona no exFAT (o `python` do venv é um symlink), por isso fica em `~/.venvs/cognoia`. O `.vscode/settings.json` local (fora do Git) passa `UV_PROJECT_ENVIRONMENT` ao terminal e aponta o interpretador para lá.
- **Rejeitado:** copiar o script do hook em vez de chamá-lo, ou executá-lo via `bash` por um wrapper em `.git/hooks`. Em exFAT o wrapper também não seria executável. O `core.hooksPath` é o mecanismo do próprio Git para isso.
- **Limite:** o `core.hooksPath` vale para o repositório inteiro, então hooks de outras ferramentas que estejam em `.git/hooks` deixam de rodar. Quem tiver outros hooks precisa movê-los também.
- **`doctor` (adendo, mesmo dia):** a verificação `git:hooks` do `cognoia doctor` usa `git_hooks_status` e avisa sobre hooks faltando, hooks não executáveis e blocos do Cognoia esquecidos em `.git/hooks` quando o `core.hooksPath` aponta para outra pasta, que o Git nunca roda. Hooks não instalados contam como `ok`, porque são opcionais (o índice se atualiza a cada consulta).
- **Verificação:** `tests/test_git_hooks_path.py` cobre o padrão `.git/hooks`, o `core.hooksPath` absoluto com `~` e o relativo, `uninstall` na mesma pasta, `not_executable`, a saída 1 do `hooks git install` e a linha do checklist. Suíte: 326 testes. No exFAT de verdade, `hooks git install` saiu com 1 e a mensagem. Com o `core.hooksPath` em ext4, instalou hooks `-rwxrwxr-x`.

### ADR-084 — Um Executor Local por Vez: Grupos `exclusive` com Trava da Máquina

- **Data:** 2026-12-21
- **Problema:** as missões `--to local` podiam ser pegas ao mesmo tempo pelo executor padrão (`local`: qwen3.5 4B no Ollama) e pelo `local-qwen4` (Qwen4 35B no llama-server, papel `local`). Cada um roda num terminal próprio, e nada os impedia de carregar os dois modelos juntos numa GPU de 6 GB, sobrecarregando a GPU e a RAM.
- **Decisão:** `QuestAgent.exclusive` e `quest_exclusive` (executor padrão) dão um nome de grupo. `quests/locks.py::machine_slot` faz executores do mesmo grupo rodarem um de cada vez **nesta máquina**, em qualquer projeto. A trava é um arquivo em `<XDG data>/cognoia/locks/<grupo>.lock` (ou `$COGNOIA_LOCKS_DIR`) com `flock` (`msvcrt.locking` no Windows). O SO solta a trava quando o processo morre, então não há trava órfã para limpar (diferente do `mkdir` dos Git hooks). O arquivo guarda quem está com a vez e desde quando, para a mensagem de espera.
- **Onde espera:** `run_quest` pega a vez **antes** de escolher e reivindicar a missão (`_run_quest_unlocked` é o corpo antigo, sem mudança). Assim quem espera não segura missão nem lease, e outro executor livre pode pegá-la. Com `--watch`, a vez é solta entre uma missão e outra.
- **Grupo por executor, não por modelo:** `exclusive_group` usa o grupo da entrada que o runner vai usar. Um `--agent` diferente do configurado fica sem grupo, porque nada diz onde o modelo dele roda. Detectar "local" pela URL foi rejeitado: o gateway LiteLLM em `127.0.0.1:4000` serve modelos locais e remotos.
- **Rejeitado:** limitar por projeto (dois projetos rodando modelos locais sobrecarregam do mesmo jeito) e ler a VRAM livre (ADR-080 já descartou: complexo e frágil).
- **Limite:** os agentes de chat (Roo, Qwen no editor) não passam pela trava. Eles rodam quando a pessoa pede, e o modelo deles está no próprio editor.
- **Neste projeto:** `quest_exclusive = "gpu"` e `exclusive = "gpu"` no `local-qwen4`. O viewer mostra o grupo no balão do agente ("Exclusivo").
- **Verificação:** `tests/test_quest_locks.py` cobre o segundo executor esperando o primeiro e dizendo quem está com a vez, grupos diferentes ou vazios sem espera, a vez solta ao sair e a escolha do grupo por entrada. Suíte: 330 testes.

### ADR-085 — `cognoia upgrade`: Atualizar o Comando e Todos os Projetos de Uma Vez

- **Data:** 2026-12-21
- **Problema:** atualizar exigia dois passos por máquina e um por projeto: `uv tool upgrade` (ou `uv tool install --force -e` na instalação editável, que o `upgrade` do uv não atualiza), e depois `cognoia init` em cada projeto. Nesta máquina são 4 projetos (cognoia, lapida, in_juria, SYSOP-AI), e nada listava quais eram.
- **Decisão:** `cognoia upgrade` (`src/cognoia/upgrade.py`, `cli/upgrade.py`) faz os dois passos e pergunta antes de cada um. `--yes` pula as perguntas; sem terminal, é obrigatório (ou `--dry-run`).
  1. **Comando:** lê o `uv-receipt.toml` da ferramenta. Na instalação editável, roda `git pull --ff-only` no checkout e `uv tool install --force -e <checkout>[extras]`, para pegar dependências novas. Instalação por git: reinstala da mesma URL. Pacote, ou `--source github`: reinstala de `https://github.com/Croncl/cognoia` (`--url` troca). Os extras instalados são mantidos. Se esse passo falhar (árvore suja, sem rede), os projetos não são tocados.
  2. **Projetos:** cada um é refeito pelo **novo** `cognoia` do PATH (`init --path P --agent none --git-hooks|--no-git-hooks`), não pelo processo que está rodando, que ainda tem o código antigo. `--agent none` atualiza os agentes já configurados sem adicionar nenhum (ADR-026). Os Git hooks só são reinstalados onde já existiam (`git_hooks_status`).
- **Registro:** o `cognoia init` grava o projeto em `<XDG data>/cognoia/projects.json` (ou `$COGNOIA_PROJECTS_FILE`), e o `uninstall` tira. Projetos ativados antes do registro aparecem com `--scan <pasta>`: até 3 níveis, sem entrar em `worktrees`, `.git`, `node_modules` ou venvs. Depois do primeiro `upgrade`, eles ficam registrados. `-p/--project` restringe a projetos escolhidos.
- **Rejeitado:** um menu interativo com uma biblioteca nova (questionary): uma pergunta sim/não por passo, com `typer.confirm`, basta e não traz dependência. Atualizar sozinho em segundo plano também foi descartado: o `git pull` e o `init` mudam arquivos dos projetos, então a pessoa precisa ver o que vai acontecer.
- **Verificação:** `tests/test_upgrade.py` cobre a leitura dos recibos (editável, git, pacote, ausente), os comandos de cada caso com extras, o registro e a varredura (worktree não conta), o `init` mantendo a escolha dos hooks, o `init` registrando o projeto, o `--dry-run` sem rodar nada (e os extras entre colchetes escapados no Rich), a ordem comando → projetos e a parada quando o comando falha. Suíte: 338 testes. Nesta máquina, `cognoia upgrade --dry-run --scan /mnt/MeuBox_XRay/Projetos` lista os 4 projetos.

### ADR-086 — `inspect_context` Lista Vizinhos Diretos Mesmo Quando São Hubs

- **Data:** 2026-12-21
- **Problema:** no benchmark de 2026-12-21 (`runs/20261221-080211`), o braço Cognoia gastou 33% a mais na tarefa "quem chama `build_protocol_body`". Ele chamava `inspect_context` e mesmo assim fazia um grep a mais. Motivo: a busca por vizinhos descartava qualquer vizinho com grau ≥ `hub_degree_threshold` (12), e os dois chamadores reais, `cli/memory.py::remember` (grau 53) e `CognoiaToolService.remember` (grau 71), têm grau alto porque **são muito chamados** pelos testes e pelo MCP. A resposta mostrava só os dois testes, sem nenhum aviso de `omitted`.
- **Decisão:** um hub é listado quando é vizinho **direto** do alvo. A busca nunca passa por ele, e hubs mais distantes (depth ≥ 2) continuam fora, que é o que o filtro sempre quis evitar: encher a lista com símbolos sem relação. Quando há mais vizinhos que os 15 exibidos, `omitted` agora diz quantos ficaram de fora e onde vê-los (antes só avisava o corte por `token_budget`).
- **Rejeitado:** subir o limiar. Ele esconderia o mesmo tipo de chamador em projetos maiores e deixaria passar hubs de verdade na expansão.
- **Verificação:** `test_a_heavily_used_direct_caller_is_still_listed` (falha sem a correção). Neste repositório, `inspect_context(build_protocol_body)` passou de 2 para 4 chamadores. No benchmark (`runs/20261221-082337`, braço Cognoia, 3 repetições, Sonnet), a tarefa de chamadores passou de 178k para **75,6k** tokens por acerto (3/3). Agora é 1 `inspect_context` e 2 turnos, sem grep; sem Cognoia, a mesma tarefa custa 134k.

### ADR-087 — Configuração do Usuário: Agentes e Executores da Máquina Valem para Todos os Projetos

- **Data:** 2026-12-21
- **Problema:** os executores do questboard (`quest_agents`), os papéis dos chats (`quest_roles`), o grupo `gpu` e o comando do modelo local estavam só no `.cognoia/config.toml` do Cognoia. O `cognoia view` dos outros projetos (lapida, in_juria, SYSOP-AI) mostrava só o Claude Code e o quadro desligado. Copiar tudo para cada projeto duplica o que é da **máquina** (que modelos e chaves ela tem, que GPU ela divide) e põe no Git de cada projeto comandos que só existem aqui. Além disso, o `init` reescrevia o `config.toml` inteiro a cada execução e apagava os comentários.
- **Decisão:**
  - `~/.config/cognoia/config.toml` (`$XDG_CONFIG_HOME`, ou `$COGNOIA_USER_CONFIG`) vale para todos os projetos. Ele aceita só as chaves da máquina: `questboard`, `quest_agent_cmd`, `quest_timeout_min`, `quest_context_tokens`, `quest_exclusive`, `review_memories_from`, `setup_agents`, `[quest_roles]` e `[quest_agents]`. As outras são ignoradas ali, porque descrevem o projeto. O `quest_test_cmd` fica no projeto, porque cada um tem seus testes.
  - O projeto vence chave a chave; `[quest_roles]` e `[quest_agents]` se juntam por nome (o mesmo nome no projeto substitui o do usuário).
  - O `save_config` nunca copia para o projeto o que veio do usuário, e não grava chave da máquina no valor padrão. Ao ler, uma chave da máquina no valor padrão é ignorada, porque versões anteriores gravavam todas as chaves e esse `questboard = false` não foi escolha de ninguém. Custo: um projeto não desliga uma chave do usuário escrevendo o padrão (ex.: `quest_exclusive = ""`).
  - `setup_agents = ["claudecode", "codex", "qwen", "roo", "continue"]`: o `init` (e portanto o `cognoia upgrade`) configura esses agentes em todos os projetos, além dos já configurados. Os arquivos locais deles (`.mcp.json`, `.codex/config.toml`, `.qwen/settings.json`, `.roo/mcp.json`, `.continue/mcpServers/`, `.vscode/`) vão para um bloco marcado do `.gitignore`, porque têm caminhos desta máquina; o `uninstall` remove o bloco.
  - O `init` só regrava o `config.toml` quando ele não existe ou quando algo mudou, e assim mantém os comentários.
  - O benchmark agêntico (`benchmarks/agentic/run.py`) roda com `COGNOIA_USER_CONFIG=/dev/null` e um registro de projetos próprio: a configuração da máquina poria a ferramenta `quest` e outros agentes nas sessões medidas, e as cópias em /tmp entrariam no `cognoia upgrade`.
- **Rejeitado:** copiar os executores para cada projeto (duplicação e Git com comandos locais); `include` de arquivos no TOML (mais um formato para manter, e tudo ainda passaria pelo projeto).
- **Verificação:** `tests/test_user_config.py` cobre a precedência e a junção por nome, que o save não copia nada do usuário, os valores padrão gravados por versões antigas, o `init` com `setup_agents` e o `.gitignore`, e os comentários preservados. Suíte: 344 testes. Nesta máquina, a configuração da máquina saiu do `config.toml` deste repositório para `~/.config/cognoia/config.toml`, e os 4 projetos carregam os mesmos 4 executores e 5 agentes.

### ADR-088 — `submit` Confere a Entrega no Git, e Placar por Agente

- **Data:** 2026-12-21
- **Problema:**
  - **Entrega sem commit:** na Q-007, o chat do Codex fez submit primeiro com a branch `master` e depois com `quest/Q-007` sem nenhum commit. As duas vezes afirmou que as docstrings estavam lá. O trabalho só chegou ao master porque um `git commit -a` do revisor levou junto as mudanças que o Codex deixou no checkout principal. O quadro aceitava qualquer texto como entrega.
  - **Delegar no escuro:** para decidir quem pega a próxima missão, o revisor contava de cabeça quem acertava de primeira.
  - **Nome de ferramenta lido como código:** o executor sem interface roda o agente com `--safe-mode`, que desliga o MCP. O ms-qwen4 leu "(inspect_context)" no pedido como se fosse um chamador a procurar no código.
- **Decisão:**
  - **Conferência no submit:** o `submit` da tool MCP e da CLI passa por `quests/checks.py::checked_submit`, que pergunta ao Git antes de mandar a missão para revisão. **Recusa** quando a branch é a do checkout principal, não existe ou não tem commits além da base, e diz se o worktree dela tem mudanças sem commit. **Avisa**, sem bloquear, quando há mudanças fora dos `targets` da missão: o aviso volta na resposta e entra no resultado como `[submit check] ...`. Sem branch, ou fora de um repositório Git, nada é bloqueado, porque o quadro também serve missões sem código. O executor (`quest run`) não muda: ele já calcula o diff e bloqueia a missão quando nada mudou.
  - **Placar:** `cognoia quest stats` mostra por agente as missões concluídas, quantas de primeira (sem nenhum `reject`), as rejeições, as que estão em andamento ou bloqueadas e o tempo médio do primeiro `claim` ao último `submit`. Tudo sai dos eventos que o quadro já guarda; nada novo é gravado.
  - **Aviso no prompt do executor:** o prompt agora diz que as ferramentas do grafo podem não estar disponíveis e que o código relacionado vem listado abaixo. O README ganhou três regras para escrever missões.
- **Rejeitado:**
  - **Exigir branch em todo submit:** missões de revisão ou de pesquisa não têm código.
  - **Bloquear mudanças fora dos alvos:** às vezes um teste ou um `__init__` precisa mudar junto, e quem decide é o revisor.
  - **Guardar o placar numa tabela:** os eventos já bastam, e uma tabela teria que ficar em dia com eles.
- **Verificação:** `tests/test_quest_checks.py` cobre a branch principal e a inexistente, a branch sem commits com mudanças pendentes (pela função e pela tool MCP), o aviso de arquivos fora dos alvos, a CLI e o placar. `test_prompt_respects_the_models_context_window` confere o aviso no prompt. Suíte: 348 testes. Neste repositório, `quest stats` mostra ms-deepseek 3/3, ms-qwen4 3/3, local 1/3 e codex 0/1.

### ADR-089 — A Memória Acompanha o Código que Muda de Lugar

- **Data:** 2026-12-24
- **Origem:** estudo do cognee e do enola (`enola-labs/enola`), que distingue "mudou de lugar" de "mudou" pelo hash do corpo. Só a ideia, sem código.
- **Problema:**
  - **Mover era igual a apagar:** o id do nó contém o caminho e a classe, então um `git mv` puro marcava as memórias como `stale` e deixava a âncora apontando para nada. No histórico deste repositório, 414 de 585 símbolos "removidos" (71%) só tinham mudado de lugar, com o corpo idêntico.
  - **Memórias de arquivo invisíveis:** o `inspect_context` procurava `branch:caminho::<file>`, mas uma memória de escopo `module` é gravada só com o caminho, então nunca aparecia. Também nunca ficava `stale` quando o arquivo era apagado. Um arquivo de subpasta passado com o escopo padrão gravava uma âncora sem efeito.
  - **Consulta parada por 5 s (achado nos testes):** desde o ADR-076, o refresh abre `BEGIN IMMEDIATE`, que trava também o `memory.db` anexado, e marcava as memórias por outra conexão. Editar sem commitar um símbolo com memória fazia cada consulta esperar 5 s pela própria trava, perder o refresh inteiro e nunca marcar a memória.
- **Decisão:**
  - **Dois passos (`ast_engine/moves.py`):** `note_removed` anota os hashes dos nós antes de saírem do grafo, só em arquivos com memória ancorada e na mesma transação da remoção; `settle_removed` roda depois que os nós novos foram gravados, reescreve as âncoras do que reapareceu e marca o resto. O que não foi achado fica anotado (marcado uma vez só), para seguir um trecho recortado agora e colado num refresh posterior.
  - **O que conta como o mesmo código:** mesmo tipo e mesmo `body_hash`, num único lugar. Uma cópia que já existia só vale com o mesmo nome qualificado; senão um `to_dict` igual em duas classes levaria a nota de uma para a outra. Dois destinos possíveis: não decide, marca `stale`.
  - **Arquivo renomeado e editado:** se o arquivo sumiu e mais da metade dos símbolos dele foi para um mesmo arquivo, ele foi para lá. Os símbolos restantes casam pelo nome e seguem a regra de sempre (assinatura mudou: `stale`; corpo mudou: `needs_review`), já com a âncora nova.
  - **Erro de sintaxe não é mudança de lugar:** se a declaração ainda está no texto do arquivo antigo, a memória não segue uma cópia.
  - **Âncora de arquivo é o caminho, em qualquer escopo.** Editar o arquivo não a marca; apagá-lo marca `stale`. Como o caminho não diz a branch, só valem as memórias gravadas na branch que perdeu o arquivo. O viewer liga essas memórias ao nó do arquivo. Handoffs ficam fora: listam arquivos, mas não são sobre eles.
  - **Memórias só são tocadas depois do commit do grafo** no refresh.
- **Rejeitado:**
  - **Semelhança de texto** (como o `git diff -M`): uma nota ligada ao símbolo errado é pior que uma nota para revisar.
  - **Voltar a memória para `active`** quando o trecho reaparece num refresh posterior: a âncora é corrigida, mas a revisão já pedida fica com a pessoa.
- **Medição:** uma memória em cada símbolo, reproduzindo três refatorações reais (1968 memórias): `stale` cai de 218 para 34, âncoras mortas de 217 para 33, nenhuma foi para um símbolo de outro nome, e o tempo de indexação é o mesmo. Consulta depois de editar um símbolo com memória: 5,01 s → 0,01 s.
- **Verificação:** `tests/test_anchor_moves.py` (arquivo renomeado, renomeado e editado, função para outro módulo, método para outra classe, apagado com um sósia, dois destinos, sem commit, recorte e colagem em refreshes separados, erro de sintaxe, memória de arquivo, outra branch) e `test_editing_a_symbol_with_a_memory_neither_waits_nor_loses_the_refresh`.

### ADR-090 — O Tipo de Quem Está Antes do Ponto

- **Data:** 2026-12-24
- **Origem:** comparação com o enola, que segue tipos e classes base. Só a ideia, sem código.
- **Problema:** o ADR-034 liga `x.foo()` só a um `foo` do mesmo arquivo ou de um importado. Um método herdado de uma classe base em outro arquivo se perdia: `db.get_memory()`, com `db: CognoiaDB`, está em `MemoryStore`, que o chamador não importa. Contra 1.171 chamadas reais entre funções do projeto, gravadas enquanto a suíte rodava, o grafo achava 78,9% (o enola, 90,4%).
- **Decisão** (`ast_engine/py_types.py`, só Python):
  - **Na extração**, cada chamada ou leitura de atributo sobre um objeto leva uma expressão de tipo curta, tirada do que está escrito no arquivo: `CognoiaDB` (anotação, `self`), `open_db()` (o que a chamada devolve), `QuestBoard.get()`, `super:Classe`. Valem anotações de parâmetro, atributo e variável, atribuições, `with ... as` e `self.x = ...` nos métodos da classe.
  - **Na resolução**, a expressão é lida contra o grafo: a classe que o arquivo enxerga (nele, num import ou reexportada por um import), as bases na ordem de busca do Python e o retorno anotado, todos lidos da assinatura já gravada.
  - **Tipo achado liga só àquele método**, como `EXTRACTED`. As versões redefinidas em subclasses (até 5) entram como `INFERRED`. Uma classe do grafo sem o método não liga a nada. `Protocol` e `ABC` mantêm também a busca por nome, senão as implementações sumiriam.
  - **Dois tipos para o mesmo nome na função são tipo nenhum**, e valem as regras do ADR-034.
  - **Propriedades** lidas sem chamada viram ligação `CALLS`.
  - **O que não deu para saber fica contado:** `x.foo()` sem destino, quando o grafo tem um `foo`, vai para a tabela `unlinked_calls` (nome, arquivo). Chamadas em nomes importados de fora do repositório não contam.
  - **Regras de ligação têm versão própria** (`EDGE_RULES_VERSION`): um índice antigo refaz só as ligações na próxima execução, sem refazer nós nem vetores.
- **Medição:**
  - Chamadas reais encontradas: 78,9% → 96,3%. Ligações: 1.343 → 1.569; das 238 novas, 204 foram vistas em execução. As 12 removidas estavam erradas.
  - No networkx, quase sem anotações, entram poucas ligações (52). O ganho lá é tirar as erradas: `self.x()` de uma classe ligado ao `x` de outra classe do mesmo arquivo.
  - Indexar do zero: 1,0 s → 1,3 s neste projeto, 3,0 s → 3,7 s no networkx.
- **Limites:** atributo de um objeto de outro arquivo (`svc.db.get()`), itens de lista (`for q in quests`) e o que um framework injeta não são seguidos. Num arquivo não alterado, uma ligação só é refeita quando o alvo some, como antes.
- **Rejeitado:** o enola como dependência (binário em Go que duplicaria o grafo); jedi ou pyright (dependência pesada e segundos por arquivo).
- **Verificação:** `tests/test_py_types.py`.

### ADR-091 — O Impacto Diz o que Não Viu

- **Data:** 2026-12-24
- **Problema:** `cognoia impact` listava os testes afetados, mas não o contrário: o que mudou e nenhum teste alcança. E um símbolo sem chamadores podia ser um símbolo que ninguém chama ou um que o grafo não soube ligar.
- **Decisão:**
  - **Teste mais próximo:** cada símbolo alterado traz o teste que chega nele com menos passos (`nearest_test`), ou entra em `no_test`. A mensagem é "nenhum teste chega nele pelo grafo", não "sem teste".
  - **Comandos e rotas ficam à parte:** quem é registrado num framework (`@app.command()`, `@router.get`) é chamado por ele, e o teste que o roda não deixa rastro no grafo. Esses símbolos, e o que só eles usam, saem com `by_framework` e sem aviso.
  - **Chamadas não ligadas** (ADR-090) aos nomes alterados aparecem em `unlinked_calls`. O `inspect_context` mostra o mesmo para o símbolo consultado.
- **Medição:** de 586 funções que a suíte executa, 580 são reconhecidas como alcançadas; sem separar os comandos seriam 538. Das 154 que não apareceram na gravação, 28 são apontadas. A gravação só tem funções que chamam ou são chamadas por outra do projeto, então parte dessas 154 pode ter rodado.
- **Verificação:** `test_impact_names_changed_code_that_no_test_reaches`.

### ADR-092 — `cognoia check`: Só o que a Mudança Piorou

- **Data:** 2026-12-24
- **Problema:** o diagnóstico de arquitetura lista tudo o que o projeto tem. A lista é longa e antiga, e ninguém age sobre ela.
- **Decisão** (`ast_engine/regressions.py`):
  - **Compara com uma base** e só relata o que uma ligação nova causou: ciclo entre arquivos e violação das camadas de `layers`. Só contam ligações `EXTRACTED`, sem testes, e que toquem um arquivo alterado.
  - **A base é um commit:** o código dele é lido do Git para uma pasta temporária e indexado sem vetores. O resultado fica guardado pelo SHA (os 4 últimos).
  - **Três lugares:** `cognoia check` (`--strict` sai com 1, para CI); a entrega de uma quest, como aviso para o revisor; e a próxima mensagem depois da edição, uma vez por problema, contra o grafo do começo da sessão.
  - **Diz o que não conferiu:** sem `layers`, a saída avisa que só olhou ciclos.
  - **Limites do modo automático:** acima de 3.000 arquivos, a entrega não constrói a base; acima de 200 mil ligações, a sessão não é acompanhada. O comando manual não tem limite.
- **Medição:** nos 176 commits deste repositório, 4 avisos, todos ciclos reais, no commit que os criou. Os dois primeiros foram desfeitos 4 e 8 dias depois; o último, `quests/board.py` ↔ `quests/checks.py`, ainda existe. O comando leva cerca de 3,6 s na primeira vez e 0,8 s com a base guardada.
- **Rejeitado:** recusar a entrega (um ciclo pode ser proposital); um hook `Stop` novo (exigiria reconfigurar cada projeto, e a mensagem seguinte já traz o aviso); os outros diagnósticos (`most_used`, `large_modules`), que mudam a cada commit.
- **Verificação:** `tests/test_regressions.py`.

### ADR-093 — O Diagrama Mermaid Explica o Projeto

- **Data:** 2026-12-24
- **Problema:** `cognoia diagram --mermaid` desenhava todos os arquivos dentro das pastas e todas as ligações entre pastas. Servia para conferir, não para entender: sem dizer para que serve cada parte, e com setas demais.
- **Decisão** (`ast_engine/diagram.py`):
  - **Uma caixa por pasta**, com o começo da docstring, o tamanho e a cor do papel (ADR-060). Com menos de 3 pastas ligadas entre si, as caixas são arquivos (até 24, os mais ligados).
  - **Só as setas que contam a estrutura:** a redução transitiva, mais a ligação principal de cada caixa. A página diz quantas ficaram de fora.
  - **Ligações contra o fluxo** (até 4) saem em vermelho tracejado com ↑, escritas da caixa de cima para a de baixo. Como seta para cima, entravam no cálculo de camadas do Mermaid e viravam o desenho.
  - **`-o arq.md`** traz também a legenda e uma tabela das pastas. `--files` mantém o mapa completo por arquivo.
  - **Clique abre a pasta no GitHub** quando o `origin` está lá. O endereço vem da configuração local do Git; nada é enviado.
  - **Camadas:** `_layers` devolve ao fluxo as ligações cortadas que, no fim, não fechavam ciclo. Vale também para a aba Arquitetura.
- **Medição:** neste repositório, 10 caixas ligadas, 16 setas e 4 tracejadas; 21 ligações diretas ficaram implícitas.
- **Limites:** pasta sem docstring mostra os arquivos mais usados. O texto sai no idioma da docstring, e a legenda, em inglês.
- **Rejeitado:** descrição por LLM (custo, e muda a cada execução), como já no ADR-046.
- **Verificação:** `tests/test_architecture.py`, e o desenho conferido no Chromium com o Mermaid 11.

### ADR-094 — A Versão Nova Herda o Tópico

- **Data:** 2026-12-24
- **Problema:** `remember` com `supersedes_id` e sem `topic_key` gravava a versão nova sem tópico. O tópico ficava sem versão ativa, e o `remember` seguinte nele não substituía a memória atual: passavam a existir duas. Aconteceu em três memórias deste repositório.
- **Decisão:** `create_memory` herda o tópico da versão substituída, como o `judge_memories` já fazia. Um `topic_key` explícito vale mais. Não herda na importação (o registro traz o próprio tópico) nem quando o tópico já tem outra versão ativa.
- **Verificação:** `test_new_version_by_id_keeps_the_topic`.

### ADR-095 — A Âncora Pode Citar Linhas

- **Data:** 2026-12-24
- **Origem:** candidato 5 da avaliação do cognee e do enola. Só a ideia, sem código.
- **Problema:** uma memória sobre uma linha de uma função longa pedia revisão a cada edição da função. Na revisão de 17 memórias pendentes, 14 continuavam corretas; 7 delas apontavam para `index_repository`.
- **Decisão** (`memory_engine/citations.py`):
  - **Alvo `arquivo.py:120` ou `arquivo.py:120-124`:** a âncora é o menor símbolo que contém as linhas, ou o nó do arquivo quando estão fora de qualquer símbolo. `memory_links.cite` guarda a quantidade de linhas e o hash delas, nunca o número da linha.
  - **Só o corpo mudou:** se as linhas citadas ainda estão no símbolo, a memória continua `active`; senão, `needs_review`. Vale no índice, no refresh e em arquivo renomeado.
  - **Assinatura mudou ou símbolo apagado:** `stale`, como antes.
  - **Espaços e linhas em branco não contam.**
  - **Na dúvida, vale o símbolo inteiro:** linha repetida no símbolo, ou o mesmo símbolo também citado inteiro. Linha inexistente ou grafo atrasado em relação ao arquivo: âncora não encontrada, com aviso.
- **Medição:** nas edições reais de corpo do histórico, a chance média de uma linha única do símbolo continuar lá é de 90% neste repositório (525 edições, 183 commits) e 82% no lapida (91 edições, 68 commits). É o teto do ganho: a linha que alguém cita pode mudar mais que a média.
- **Limites:** a linha pode continuar igual e o que está em volta mudar o sentido dela; citar é dizer que a nota é sobre aquelas linhas. Confirmar uma memória cuja linha mudou não refaz a citação: ela volta a pedir revisão a cada edição, até ser gravada de novo. Notebooks não aceitam citação. As memórias antigas continuam no símbolo inteiro.
- **Rejeitado:** deduzir as linhas do texto da memória (erraria em silêncio) e guardar o texto citado (o hash basta).
- **Verificação:** `tests/test_cited_lines.py`.

### ADR-096 — Skills no Cline: Só as Leves do ECC

- **Data:** 2026-12-24
- **Contexto:** o Cline 4.1.30 lê skills do projeto (`.clinerules/skills`, `.cline/skills`, `.claude/skills`, `.agents/skills`) e as globais de `~/.cline/skills` e `~/.agents/skills`, mas não de `~/.claude/skills`. Segue links simbólicos. A skill `cognoia` do projeto já chega a ele.
- **Decisão:** `integrations/ecc/install.sh --cline` instala `verification-loop` e `conventional-commit-review` em `~/.cline/skills`, do mesmo commit fixo, baixando só os dois arquivos. Com `--uninstall`, remove as duas.
- **Por quê:** o Cline costuma usar um modelo local com 32 mil tokens de contexto. `tdd-workflow`, `python-testing` e `git-workflow` têm de 4 a 6 mil tokens cada.
- **Rejeitado:** instalar em `~/.agents/skills` (outros agentes também leem essa pasta) e escrever um bloco de precedência global (a `.clinerules/cognoia.md` do projeto já põe o Cognoia primeiro).
- **Verificação:** instalar, reinstalar, versão inexistente e remover, em pasta temporária (`CLINE_HOME`).

## Checklist para Verificação Posterior em Campo

1. **Embeddings reais (`BAAI/bge-m3`):** instalar `uv sync --extra vec`, executar `cognoia init` (sem `--no-vec`) em um repositório real com código e memórias em PT-BR/EN e validar qualidade e latência de indexação/query/ColBERT (`--rerank`).
2. **Integração MCP & Hooks ao vivo:** rodar `cognoia setup claudecode` (ou `gemini`/`cursor`) em um projeto de teste e verificar logs de `SessionStart`, `UserPromptSubmit`, `PreToolUse` e chamadas reais às tools via `cognoia mcp` (incluindo `graph_overview(mode="diagnostics")`). *Feito no Claude Code (Linux, dez/2026).*
3. **Visualizador no navegador:** executar `cognoia view` em um repositório indexado com memórias versionadas e inspecionar visualmente os filtros Estrutura / Memórias / Histórico e o painel de Diagnostics.
4. **Git hooks reais:** executar `cognoia hooks git install`, realizar commits/checkouts e confirmar atualização incremental automática de `structure.db` e detecção de `stale` / `needs_review`.
5. **Windows e macOS:** rodar a suíte e os git hooks (script bash executado pelo Git for Windows) fora do Linux; atenção a caminhos com espaços ou acentos.
6. **Fluxo de equipe com memórias:** clonar o repositório em outra máquina, confirmar que as memórias chegam como não verificadas, revisar com `cognoia memory review` e aprovar com `verify`.
7. **Conjunto de avaliação:** ampliar `.cognoia/eval.jsonl` com perguntas reais do dia a dia e acompanhar `cognoia eval run` a cada mudança na busca.

## ADR-096: handoff retido é anunciado, sem o conteúdo (2026-12-29)

- **Contexto:** numa segunda máquina o handoff chega não verificado (ADR-020) e sumia sem aviso específico: o agente retomava por notas velhas. `cognoia memory handoff` ainda imprimia o texto não verificado, e um agente pode rodar esse comando.
- **Decisão:** o SessionStart diz que o handoff do branch está retido (só a data; o título é texto não confiável). `cognoia memory handoff` não mostra o título nem o corpo de um handoff não verificado; a leitura é pelo `cognoia memory review`.
- **Não muda:** a confiança continua local e só humana. Assinatura de memórias com chave do usuário, para evitar aprovar de novo em cada máquina, é uma proposta ainda não aprovada.

## ADR-097: sem handoff após compactar, e aviso de conversa longa (2026-12-29)

- **Contexto:** depois de compactar, o resumo do cliente já cobre a conversa, e o handoff reinjetado era redundante; num caso real era de outro agente (há um por branch). Na análise de uso, 97% dos tokens eram releitura de cache e sessões longas concentravam o custo.
- **Decisão:** o SessionStart de `compact` manda só as regras globais. O UserPromptSubmit lê o tamanho do contexto na transcrição e, acima de `context_warn_tokens` (120 mil; pico mediano de 148 mil em 22 sessões deste projeto), avisa o usuário e o agente; repete a cada metade do limite a mais.
- **Limites:** o Cognoia não sabe se a próxima tarefa tem relação com a atual, então o aviso dá as duas saídas. A economia do aviso não foi medida.

## ADR-098: revisão cruzada sem interface, revisor por missão e sandbox (2026-12-31)

- **Contexto:** o usuário quer dois Clines sem interface (um pela API do OpenRouter, um com modelo local), cada um revisando o outro, com Codex e Antigravity também como executores, e o Claude Code como orquestrador que revisa só o complexo. Faltavam o revisor automático, a escolha do revisor e uma barreira além da worktree.
- **Quem revisa:** coluna `reviewer` na missão. Quem posta decide: `--complex` (o líder, `quest_lead`), `--reviewer`, ou nada, e então vale o `reviewed_by` do executor que fez. O quadro recusa parecer de quem não é o revisor, o líder ou `human`. Sem revisor definido, vale a regra antiga (qualquer um, menos o autor). Trocar depois: `quest reviewer`; o autor não pode.
- **`quest run --review`:** o runner decide o que não pede julgamento e só então chama o modelo.
  - Testes refeitos num checkout limpo do commit entregue. Falhou: rejeita com a saída. Falha também no commit de origem, ou não há testes: líder.
  - `reviews = "small"` (padrão): limites de arquivos e linhas, só nos alvos, sem tocar em teste existente nem em configuração. Fora disso, passa ao próximo revisor indicado ou ao líder.
  - Parecer com código sorteado por revisão. Ausente, duplo, com saída diferente de zero ou tempo esgotado: continua em `review`; após 2 falhas no mesmo commit, passa adiante. Cada passagem tira um nome da lista, então termina.
  - O revisor roda no commit de **origem**, só para leitura: no commit entregue, um `.clinerules` do autor viraria instrução.
  - Aprovar não mescla. `quest board` lista as aprovadas fora do HEAD. Um squash não é reconhecido pelo Git e continua na lista até apagar a branch.
- **Sandbox (`quests/sandbox.py`, bubblewrap):** o nome do agente é autodeclarado (`COGNOIA_AGENT`, `--as`), então um executor que aprova as próprias ações poderia assinar a revisão como outro. Dentro do sandbox o quadro não existe, o `.git` é só leitura (inclusive o arquivo `.git` da worktree, que poderia apontar o git do runner para outro lugar), a pasta pessoal, os outros discos e `/run` somem, e só um conjunto fixo de variáveis passa. Testes rodam sem rede. Obrigatório para revisar; opcional para executar, porque comandos já configurados dependem da pasta pessoal.
- **O Cline nunca usa Claude (regra do usuário):** o padrão do Cline 3.0.77 é `anthropic/claude-sonnet-5.5`. O runner recusa, antes do `claim`, `cline` sem `-P`/`-m`, com nome de modelo ou provedor Claude, ou com roteador `auto`. O usuário escolhe o modelo: `{model}` recebe `model` ou `--model`, sem valor padrão. Limite: um gateway que esconda um Claude atrás de outro nome não é detectado.
- **Antigravity:** `--no-server`, porque o `agy` pode se ligar a um servidor já aberto, que roda fora do sandbox.
- **Rejeitado:**
  - confiar só na recusa do autor (a identidade é autodeclarada);
  - `cline --plan` como garantia de só leitura (a documentação não diz o que ele bloqueia);
  - parecer em arquivo (o revisor precisaria de escrita);
  - campo "complexidade" à parte (só servia para escolher o revisor).
- **Limites:** a rede continua aberta para o agente, que pode enviar o que lê, inclusive a própria chave. Projetos cujos testes precisam de rede ou Docker acabam com o líder. O sandbox é só Linux.

## ADR-099: o líder revisa por padrão, tipos de missão, `fallback` e `quest setup` (2026-12-31)

- **Contexto:** o usuário quer rotear por tipo (código no modelo local, pesado na nuvem), o Claude revisando, três executores (local, pago, gratuito), tudo montado uma vez e reaproveitado em outros projetos.
- **Revisão:** `quest_cross_review` desligado por padrão: o que um executor com entrada em `quest_agents` faz espera o `quest_lead`; `reviewed_by` só vale com a opção ligada. Substitui o padrão do ADR-098.
- **Tipos:** `[quest_types]` no projeto; `--type` (ou o nome em `to`) escolhe o destino ao postar. Sem coluna nova no quadro.
- **`fallback`:** agente que sai com erro entrega a missão ao outro executor, com o commit parcial; evento `fallback`; quem já falhou não a recebe de novo. O Cline 3.0.77 sai com 1 em modelo inválido e cota esgotada (testado), então o código de saída basta.
- **`quest setup`:** máquina na configuração do usuário (só se não houver executor), projeto em `[quest_types]` (acrescentado ao fim, mantendo comentários) e bloco marcado no `CLAUDE.md`. Pago e gratuito usam o mesmo `--data-dir`: três chamadas simultâneas funcionaram.
- **Rejeitado:** reconhecer "cota esgotada" pelo texto (cada provedor escreve de um jeito); `fallback` ligado por padrão (gratuito para pago gasta dinheiro); campo de tipo no quadro.
- **Limites:** o sandbox não expõe a GPU; Blender não foi testado. O gratuito e o pago leem a mesma chave.

## ADR-100: o sandbox libera o que o programa do executor precisa para iniciar (2026-12-31)

- **Contexto:** com `npm -g` num prefixo da pasta pessoal e o Node descompactado nela, o `bwrap` não achava o `cline` (`execvp cline: No such file or directory`). O runner bloqueou 46 missões em menos de um minuto. O `read_dirs` gerado pelo `quest setup` só cobria o pacote, não o atalho nem o Node.
- **Decisão:** `sandbox.wrap` segue os links do programa e o interpretador do shebang e monta, só para leitura, as pastas `bin` e `node_modules` do caminho. Vale para configurações já existentes, sem mudá-las.
- **Limite de exposição:** só pastas com esses dois nomes, só dentro do que o sandbox esconde, nunca dentro nem acima do checkout principal.
- **Rejeitado:** montar o prefixo inteiro (`~/.local` tem dados e chaves de outros executores); corrigir só o `quest setup` (não alcança quem já configurou).
