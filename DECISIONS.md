# DECISIONS.md — Registro de Decisões Arquiteturais e Verificação (Cognoia)

> Documento de registro das decisões técnicas tomadas durante a elaboração e implementação do **Cognoia** a partir da especificação inicial `primeiro.md` (removida; consulte com `git show 096bbd2:primeiro.md`), para auditoria e verificação posterior.

---

## Resumo Executivo da Implementação

- **Especificação de origem:** `primeiro.md`, no histórico do Git (`git show 096bbd2:primeiro.md`)
- **Arquitetura consolidada:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Plano por fases:** todas as 4 fases implementadas (Core Storage/Git/AST/CLI, Memory Engine/Hybrid Retriever, FastMCP/Hooks/Skill/Setup, Extratores SQL/Docs/Web Viewer).
- **Verificação automatizada atual:**
  - `uv run --offline ruff check src tests` → `All checks passed!`
  - `uv run --offline pytest -v` → **12/12 testes passando** em 2.01s.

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
  - **CLI e Viewer:** comando `cognoia doctor [--json]` ([src/cognoia/cli.py](src/cognoia/cli.py)), endpoint `/api/diagnostics` no [src/cognoia/viewer/server.py](src/cognoia/viewer/server.py) e instrução explícita em [src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md) e [src/cognoia/agents/setup.py](src/cognoia/agents/setup.py).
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
  - **Zero overhead nos agentes:** nenhuma informação de telemetria é retornada nos payloads MCP; a visualização é exclusivamente local para humanos via `cognoia stats [--json]` ([src/cognoia/cli.py](src/cognoia/cli.py)) e `/api/graph` no viewer ([src/cognoia/viewer/server.py](src/cognoia/viewer/server.py)).
- **Verificação:** coberto por [tests/test_telemetry.py](tests/test_telemetry.py).

---

## Checklist para Verificação Posterior em Campo

1. **Embeddings reais (`BAAI/bge-m3`):** instalar `uv sync --extra vec`, executar `cognoia init` (sem `--no-vec`) em um repositório real com código e memórias em PT-BR/EN e validar qualidade e latência de indexação/query/ColBERT (`--rerank`).
2. **Integração MCP & Hooks ao vivo:** rodar `cognoia setup claudecode` (ou `gemini`/`cursor`) em um projeto de teste e verificar logs de `SessionStart`, `UserPromptSubmit`, `PreToolUse` e chamadas reais às 6 tools via `cognoia mcp` (incluindo `graph_overview(mode="diagnostics")`).
3. **Visualizador no navegador:** executar `cognoia view` em um repositório indexado com memórias versionadas e inspecionar visualmente os filtros Estrutura / Memórias / Histórico e o painel de Diagnostics.
4. **Git hooks reais:** executar `cognoia hooks git install`, realizar commits/checkouts e confirmar atualização incremental automática de `structure.db` e detecção de `stale` / `needs_review`.
