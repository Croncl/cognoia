---

## ARCHITECTURE.md — SynGraph

> Especificação arquitetural do **SynGraph**: grafo estrutural de código + memória episódica versionada + embeddings locais multi-representação, integrado nativamente ao Git e aos principais agentes de código (Claude Code, Codex, Cursor, Gemini CLI, Antigravity).

---

## 1. Filosofia e Princípios

**Zero tokens externos para indexação.** Todo processamento de código — parsing AST, geração de embeddings, busca, staleness detection — acontece localmente. Nenhum fragmento de código é enviado para APIs externas durante indexação. Tokens do Claude e outros agentes são consumidos apenas na injeção de contexto, e somente em matches de alta confiança.

**O grafo é a memória de trabalho, não o contexto.** O agente não precisa carregar arquivos — ele consulta o grafo e recebe apenas o que precisa: assinatura de um símbolo, seus vizinhos diretos, e as decisões históricas ancoradas nele. O contexto cresce cirurgicamente, não exponencialmente.

**Memória ancorada no código real.** Decisões e correções ficam ligadas a nós AST específicos. Quando o código muda, a âncora detecta automaticamente e marca a memória para revisão. Sem memória "podre" silenciosa.

**Dois bancos, responsabilidades distintas.** O grafo estrutural é cache reconstruível. As memórias são conhecimento acumulado. Nunca devem ficar no mesmo arquivo binário.

---

## 2. Inventário dos Projetos Originais

### 2.1 Graphify-Labs/graphify — o que absorve

Pipeline modular Python com Tree-sitter AST determinístico (zero tokens de LLM para código) cobrindo ~40 linguagens. Grafo em NetworkX com detecção de comunidades via Leiden. Análise topológica: god nodes, shortest path, subsystems. Exportação para `graph.json`, `GRAPH_REPORT.md`, `graph.html`. Servidor MCP com tools de query e PR. Hooks `PreToolUse` (`Bash|Grep`, `Read|Glob`) e `SessionStart` no Claude Code como `hook-guard`.

**Lacuna absorvida pelo SynGraph:** não possui memória episódica, não versiona decisões, não detecta staleness de memórias por diff de AST, não tem embeddings multi-representação locais.

### 2.2 AEndrix03/Graft — o que absorve

Motor local-first em SQLite com FTS5 (BM25 lexical) + sqlite-vec (vetorial) e fusão via Reciprocal Rank Fusion. Confidence gating: classifica resultados em `STRONG`, `WEAK`, `MISS` para não poluir contexto com memórias fracas. Ciclo de vida de memórias: `recall`, `store`, `supersede` (versão anterior preservada, nunca destruída). Hooks `SessionStart`, `UserPromptSubmit` (auto-recall antes do raciocínio), `PreToolUse`.

**Lacuna absorvida pelo SynGraph:** não possui compilador AST multi-linguagem completo, sem análise topológica, sem invalidação automática ancorada em diff de AST.

---

## 3. Eliminação de Redundâncias

| Redundância se usados separados | Solução SynGraph | Economia |
|---|---|---|
| Dois storages: `graph.json` + caches JSON (Graphify) e SQLite (Graft) | Dois SQLites especializados (`structure.db` + `memory.db`) com `ATTACH DATABASE` para queries cruzadas | Zero duplicação de nós; leitura pontual sem carregar JSON de megabytes em RAM |
| Dois grafos desconexos: estrutural sem memória, memória sem AST | Grafo heterogêneo único: nós de código ligados a nós de memória por arestas `ABOUT`, `FIXED_IN`, `CONSTRAINS` | Uma query devolve impacto estrutural e armadilhas históricas juntas |
| Dois conjuntos de hooks duplicados com tokens injetados em paralelo | Um dispatcher de hooks com orçamento de tokens por turno e gating rígido | Elimina injeção duplicada; latência pré-ação reduzida |
| ~15 tools MCP de dois servidores competindo no prompt | 6 tools consolidadas com schemas simples gerados por `fastmcp` | Centenas de tokens de definição de schema economizados por turno |
| Dois visualizadores | Um viewer local com filtro por camada: Estrutura, Memórias, Histórico | Interface única de inspeção e auditoria |

---

## 4. Modelo de Embeddings — BGE-M3 como Padrão

### 4.1 Por que BGE-M3 e não embeddings via API

Qualquer embedding via API (OpenAI, Cohere, Voyage) consome tokens do budget do agente e envia fragmentos do código para servidores externos. O BGE-M3 inverte isso: processa localmente, zero tokens externos, funciona offline.

Além do custo zero, o BGE-M3 tem propriedades estruturalmente superiores para o caso de uso do SynGraph:

**Multi-representação simultânea em uma única passagem:**

*Dense embeddings* (768-dim): busca semântica por similaridade de conceito. Encontra "onde é feita autenticação" mesmo que o código use termos diferentes.

*Sparse embeddings* (léxico neural, equivalente a BM25 treinado): captura termos exatos como nomes de função (`refresh_token`, `handle_packet`). Crítico para código onde o nome exato do símbolo importa mais que a semântica.

*ColBERT late interaction*: re-ranking de alta precisão por interação tardia entre query e documento. Usado apenas como terceiro estágio de re-ranking sob demanda — nunca em indexação, onde o custo seria proibitivo.

**Multi-lingual nativo:** um único modelo cobre PT-BR, inglês e qualquer mistura. Comentários em português, docstrings em inglês, nomes de variáveis em qualquer língua — sem degradação. Modelos menores treinados só em inglês falham silenciosamente em memórias escritas em PT-BR.

**Contexto de 8192 tokens:** embedda funções longas, classes inteiras ou blocos de docstring completos sem truncar.

**CPU e GPU sem mudança de configuração:** detecção automática CUDA → MPS (Apple Silicon) → CPU, usando fp16 em GPU e fp32 em CPU.

### 4.2 Dois Perfis de Embedding por Tipo de Dado

**Nós AST (código):** sparse + dense ativados. O sparse captura nomes de símbolo exatos; o dense captura semântica da lógica. ColBERT desabilitado na indexação.

**Memórias textuais (decisões, correções, gotchas):** dense apenas. Sparse gera ruído em texto narrativo em PT-BR. ColBERT ativado como re-ranker pontual quando o score de dense for ambíguo entre dois resultados.

**Docs e PDFs:** dense + ColBERT como re-ranker. Sparse opcional dependendo da densidade técnica do documento.

### 4.3 Hierarquia de Backends

```
Padrão:    BGE-M3 local (dense + sparse) + FTS5
Fallback:  FTS5-only via flag --no-vec (zero download, busca lexical pura)
Opt-in:    ColBERT como re-ranker pontual via flag --rerank
```

Download único de ~285MB (fp16 quantizado) no `syngraph init`. Para ambientes restritos, `--no-vec` ativa o modo FTS5-only.

---

## 5. Arquitetura de Storage — Dois SQLites com ATTACH

### 5.1 `structure.db` — Cache Reconstruível

Sempre no `.gitignore`. Recriado por `syngraph index --full`. Contém: `index_state`, `files`, `code_nodes`, `code_edges`, `communities`, `vec_dense` (embeddings de nós AST), `vec_sparse` (sparse de nós AST).

Se apagado, `syngraph index --full` recria em minutos a partir do código atual. Nenhuma perda de conhecimento.

### 5.2 `memory.db` — Conhecimento Acumulado

Opcional no `.gitignore` — decisão explícita do time. Contém: `memories`, `memory_links`, `vec_dense` (embeddings de memórias), histórico de versões (`superseded`, `stale`).

Para projetos individuais: pode ser commitado diretamente se pequeno (< 10MB), eliminando a necessidade de sync JSONL. Para times maiores: export incremental via `.syngraph/memories.jsonl` com diffs limpos e legíveis em PRs.

**Separação com queries cruzadas via ATTACH:**
```sql
ATTACH DATABASE '.syngraph/memory.db' AS mem;

-- Query que cruza os dois bancos em uma operação
SELECT m.title, m.body, m.status
FROM mem.memories m
JOIN mem.memory_links ml ON ml.memory_id = m.id
JOIN code_nodes cn ON cn.id = ml.node_id
WHERE cn.name = 'refresh_token'
  AND m.status = 'active';
```

---

## 6. Schema SQLite Unificado

### 6.1 `structure.db`

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Estado de indexação por branch/worktree
CREATE TABLE IF NOT EXISTS index_state (
    branch           TEXT PRIMARY KEY,
    last_commit_sha  TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- Arquivos rastreados (cache incremental por hash)
CREATE TABLE IF NOT EXISTS files (
    id          INTEGER PRIMARY KEY,
    branch      TEXT NOT NULL,
    path        TEXT NOT NULL,
    file_hash   TEXT NOT NULL,
    kind        TEXT NOT NULL,  -- 'code' | 'doc' | 'schema' | 'config' | 'notebook'
    language    TEXT,
    updated_at  TEXT NOT NULL,
    UNIQUE(branch, path)
);

-- Nós do grafo estrutural
CREATE TABLE IF NOT EXISTS code_nodes (
    id              TEXT PRIMARY KEY,  -- 'branch:path::symbol'
    branch          TEXT NOT NULL,
    file_id         INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,     -- 'file' | 'class' | 'function' | 'table'
                                       -- 'doc_section' | 'notebook_cell'
    name            TEXT NOT NULL,
    signature       TEXT,
    start_line      INTEGER,
    end_line        INTEGER,
    community_id    INTEGER,
    degree_score    INTEGER DEFAULT 0,
    signature_hash  TEXT,   -- hash da assinatura pública: stale imediato se mudar
    body_hash       TEXT    -- hash do corpo completo: needs_review se mudar
);

-- Arestas estruturais
CREATE TABLE IF NOT EXISTS code_edges (
    src_id      TEXT NOT NULL REFERENCES code_nodes(id) ON DELETE CASCADE,
    dst_id      TEXT NOT NULL REFERENCES code_nodes(id) ON DELETE CASCADE,
    edge_type   TEXT NOT NULL,       -- 'CALLS' | 'IMPORTS' | 'INHERITS'
                                     -- 'DOCUMENTS' | 'QUERIES' | 'CELL_USES'
    confidence  TEXT NOT NULL DEFAULT 'EXTRACTED',  -- 'EXTRACTED' | 'INFERRED'
    source      TEXT NOT NULL DEFAULT 'ast',         -- 'ast' | 'import_resolver'
                                                     -- | 'manual' | 'llm_inferred'
    PRIMARY KEY (src_id, dst_id, edge_type)
);

-- Busca lexical rápida (zero custo de modelo)
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    entity_type,   -- 'code' | 'memory'
    entity_id UNINDEXED,
    title,
    content,
    tokenize = 'unicode61'
);

-- Embeddings dense (BGE-M3 dense output, 768-dim)
CREATE VIRTUAL TABLE IF NOT EXISTS vec_dense USING vec0(
    entity_id    TEXT,
    entity_type  TEXT,
    embedding    FLOAT[768]
);

-- Embeddings sparse (BGE-M3 sparse output, formato compacto)
CREATE TABLE IF NOT EXISTS vec_sparse (
    entity_id    TEXT NOT NULL,
    entity_type  TEXT NOT NULL,
    tokens       TEXT NOT NULL,  -- JSON: {"token": weight, ...}
    PRIMARY KEY (entity_id, entity_type)
);

-- Índices críticos para performance
CREATE INDEX IF NOT EXISTS idx_nodes_branch_file
    ON code_nodes(branch, file_id);
CREATE INDEX IF NOT EXISTS idx_nodes_community
    ON code_nodes(community_id);
CREATE INDEX IF NOT EXISTS idx_nodes_name
    ON code_nodes(name, branch);
CREATE INDEX IF NOT EXISTS idx_edges_src ON code_edges(src_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON code_edges(dst_id);
```

### 6.2 `memory.db`

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Memórias episódicas versionadas (append-only, nunca destruídas)
CREATE TABLE IF NOT EXISTS memories (
    id              TEXT PRIMARY KEY,   -- ULID estável
    kind            TEXT NOT NULL,      -- 'decision' | 'bugfix' | 'gotcha'
                                        -- | 'constraint' | 'notebook_finding'
    scope           TEXT NOT NULL DEFAULT 'symbol',  -- 'symbol' | 'module' | 'global'
    title           TEXT NOT NULL,
    body            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
                    -- 'active' | 'stale' | 'needs_review' | 'superseded'
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes_id   TEXT REFERENCES memories(id),
    branch          TEXT NOT NULL,
    commit_sha      TEXT,
    created_at      TEXT NOT NULL,
    revalidated_at  TEXT
);

-- Ancoragem memória <-> nó estrutural ou arquivo
CREATE TABLE IF NOT EXISTS memory_links (
    memory_id   TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    target_id   TEXT NOT NULL,   -- code_nodes.id OU files.id
    target_kind TEXT NOT NULL,   -- 'node' | 'file'
    relation    TEXT NOT NULL DEFAULT 'ABOUT',
                -- 'ABOUT' | 'FIXED_IN' | 'CONSTRAINS' | 'OBSERVED_IN'
    PRIMARY KEY (memory_id, target_id, relation)
);

-- Embeddings dense das memórias
CREATE VIRTUAL TABLE IF NOT EXISTS vec_memory_dense USING vec0(
    memory_id  TEXT,
    embedding  FLOAT[768]
);

-- Índices críticos
CREATE INDEX IF NOT EXISTS idx_memories_status_branch
    ON memories(status, branch);
CREATE INDEX IF NOT EXISTS idx_links_target
    ON memory_links(target_id, relation);
CREATE INDEX IF NOT EXISTS idx_links_memory
    ON memory_links(memory_id);
```

---

## 7. Integração com Git

### 7.1 Regras Fundamentais

**Não reinventar o Git para código.** O `structure.db` espelha apenas o estado do `HEAD` da branch atual, indexado por `(branch, file_path, file_hash, commit_sha)`. O histórico de código vive no Git — não no SynGraph.

**Não perder o histórico de decisões.** O `memory.db` é append-only. Memórias nunca são destruídas em atualizações normais. Uma nova versão cria uma aresta `SUPERSEDES` apontando para a anterior.

**`pygit2` como implementação padrão do git bridge.** Substituição do subprocess com parsing de texto por bindings nativos do libgit2: mais robusto em worktrees múltiplos, submodules, repositórios com `core.quotePath=true` e ambientes Windows. Acesso tipado a diff, refs e branch atual sem risco de parsing incorreto de output de texto.

### 7.2 Fluxo de Indexação Incremental

No `post-commit`, `post-checkout` e `post-merge`: compara `last_indexed_sha` com `HEAD` via `pygit2`. Re-parseia via Tree-sitter apenas os arquivos com `file_hash` alterado. Atualiza `structure.db` apenas para os nós afetados.

### 7.3 Staleness Detection — Dois Níveis

Quando o Tree-sitter detecta mudança em um símbolo indexado:

**`signature_hash` mudou** (nome, parâmetros, decoradores, tipo de retorno): memórias ancoradas nesse nó recebem `status = 'stale'` imediatamente. O agente é notificado no `SessionStart`.

**`body_hash` mudou** (corpo da função, sem mudança de assinatura): memórias ancoradas recebem `status = 'needs_review'` — alerta mais suave que não bloqueia o agente mas aparece em `syngraph stale`.

Memórias com `scope = 'global'` nunca recebem staleness automático — só invalidação manual.

### 7.4 Suporte a Múltiplas Branches

Nós e arquivos são indexados por `branch`. Troca de branch via `git checkout` dispara reindexação incremental apenas dos arquivos que diferem entre as branches. Worktrees múltiplos são suportados nativamente pelo `pygit2` sem configuração adicional.

---

## 8. Extração AST — Tipos de Nó Suportados

### 8.1 Código (via Tree-sitter, ~40 linguagens)

`file`, `class`, `function`, `method`, `interface`, `enum`, `constant`

Arestas: `CALLS`, `IMPORTS`, `INHERITS`, `MIXES_IN`, `IMPLEMENTS`

### 8.2 Notebooks Jupyter (`.ipynb`) — Extrator de Primeira Classe

Cada célula de código vira um nó `notebook_cell` com `name = cell_NNN`. O conteúdo é passado ao Tree-sitter Python normalmente — a célula é código Python válido na maioria dos casos. Células de markdown viram nós `doc_section` e são linkadas às células adjacentes por arestas `DOCUMENTS`. Outputs de células com métricas ou resultados podem ser armazenados como memória automática com `kind = 'notebook_finding'` via heurística: células que produzem DataFrames, scores, plots. Importações entre células são rastreadas por análise estática de nomes definidos e usados.

### 8.3 Schemas SQL

Tabelas, views, índices e foreign keys viram nós com arestas `REFERENCES` e `QUERIES` (quando código Python referencia o nome da tabela como string).

### 8.4 Docs e PDFs (opcional, requer backend LLM configurado)

Seções viram nós `doc_section` linkados por `DOCUMENTS` aos símbolos de código que mencionam. Sem backend configurado, docs são ignorados na indexação semântica mas incluídos no FTS5.

---

## 9. Busca Híbrida — Retriever

### 9.1 Pipeline de Busca

**Estágio 1 — Resolução de Símbolo:** se a query contém um nome que existe exatamente em `code_nodes.name`, retorna imediatamente com `STRONG`. Custo: um índice lookup em SQLite.

**Estágio 2 — Busca Paralela:**
- FTS5 BM25: busca lexical em títulos e conteúdo de nós e memórias
- BGE-M3 sparse: busca léxico-neural em `vec_sparse`
- BGE-M3 dense: busca semântica em `vec_dense` via HNSW (sqlite-vec)

Fusão dos três rankings via Reciprocal Rank Fusion (RRF).

**Estágio 3 — Confidence Gating:**
- `STRONG`: score RRF acima do limiar superior → injeta no contexto
- `WEAK`: score entre limiares → não injeta, mas registra no log
- `MISS`: score abaixo do limiar inferior → não faz nada

**Estágio 4 — Re-ranking ColBERT (sob demanda):** ativado apenas quando o gating retorna `WEAK` e dois resultados têm scores muito próximos. ColBERT re-rankeia o par e decide qual promover para `STRONG` ou descartar. Não é executado em indexação nem em buscas `STRONG` diretas.

### 9.2 Perfis de Busca por Contexto

Hooks de prompt (`UserPromptSubmit`): FTS5 + sparse apenas (< 30ms). Dense e ColBERT são lentos demais para interceptar cada prompt.

Tools MCP (`query_brain`, `inspect_context`): pipeline completo com dense + sparse + RRF. O agente chamou explicitamente — pode aguardar 100–300ms por uma resposta mais precisa.

---

## 10. Escopo das Memórias

### 10.1 Três Categorias

**Symbol-scoped:** âncora em `code_nodes`. Ex.: "a função `refresh_token` não pode ser chamada sem validar o tenant antes". Sujeita a staleness automático por diff de assinatura.

**Module-scoped:** âncora em `files`. Ex.: "todo o módulo de autenticação usa o padrão Repository, não acesso direto ao ORM". Staleness manual ou quando o arquivo é removido.

**Global-scoped:** sem âncora de código. Ex.: "nunca cachear endpoints autenticados". Injetada automaticamente no `SessionStart` se poucas (< 5). Invalidação apenas manual.

---

## 11. Ferramentas MCP — 6 Tools Consolidadas

Servidor MCP implementado com `fastmcp`: schemas JSON gerados automaticamente de type hints Python, serialização e streaming nativos, zero boilerplate de protocolo stdio.

**`inspect_context(target, depth=1)`**
Substitui: `get_node` + `get_neighbors` + `graft query`
Dado um arquivo, símbolo ou caminho: retorna assinatura e intervalo de linhas, vizinhos diretos filtrados (god nodes suprimidos por padrão), memórias `active` ancoradas nesses nós, e alertas de memórias `stale` ou `needs_review` presentes.

**`query_brain(question, scope="all", limit=6)`**
Substitui: `query_graph` + `recall`
Pipeline completo de busca híbrida com confidence gating. Retorna apenas títulos e resumos curtos, nunca conteúdo integral de arquivos.

**`trace_path(src, dst)`**
Substitui: `shortest_path` + `affected`
Caminho mínimo entre dois símbolos com tag de confiança por aresta (`EXTRACTED` / `INFERRED`). Score final = confiança do hop mais fraco. Traversal reverso: o que quebra se `src` mudar.

**`graph_overview(mode)`**
Substitui: `god_nodes` + `get_community` + `graph_stats`
`mode="hubs"`: nós mais centrais (god nodes) com grau e comunidade. `mode="clusters"`: subsistemas detectados com label LLM-free. `mode="stats"`: tamanho do grafo, linguagens, distribuição de arestas.

**`remember(kind, title, body, targets=[], scope="symbol", supersedes_id=None)`**
Persiste decisão, correção ou restrição ancorada no `commit_sha` e `branch` atuais. `targets` recebe IDs de `code_nodes` ou `files`. `supersedes_id` marca versão anterior como `superseded` e preserva o histórico.

**`memory_ops(action, memory_id, reason=None)`**
Substitui: `get_history` + `revalidate_memory`
`action="history"`: versões anteriores e commits associados (só chamada sob demanda). `action="confirm"`: revalida memória `stale` após verificar que ainda é válida. `action="supersede"`: aposenta a memória com registro de razão.

---

## 12. Política de Hooks e SKILL.md

### 12.1 Dispatcher Unificado de Hooks

**`SessionStart` (e pós-`compact`):**
Injeta máximo ~200 tokens: branch atual, contagem de nós e memórias ativas, lista de memórias `global` (se < 5), e alerta se existirem memórias `stale` ou `needs_review` pendentes.

**`UserPromptSubmit` (Recall Cirúrgico com Gating):**
Busca rápida via FTS5 + sparse (< 30ms). `MISS` ou `WEAK`: não injeta nada — zero tokens desperdiçados. `STRONG`: injeta até 3 resumos curtos de memórias ativas e caminhos de nós mais relevantes (máx. ~300 tokens).

**`PreToolUse` (`Bash|Grep|Glob|Read`) — Hook-Guard Inteligente:**
Intercepta buscas exploratórias amplas: `Grep`/`Glob` genérico sem query prévia ao grafo na sessão, ou leitura repetida do mesmo arquivo sem consulta a `inspect_context`. Orienta o agente a usar `query_brain` ou `inspect_context` primeiro. Não bloqueia leitura pontual de intervalo de linhas já localizado pelo grafo.

### 12.2 SKILL.md — Regras Enxutas

1. Antes de explorar com `Glob`/`Grep`/`Read`: chame `query_brain` ou `inspect_context` para localizar arquivo, linhas e regras históricas já conhecidas.
2. Leia apenas o trecho necessário: use `start_line`/`end_line` retornados pelo grafo.
3. Não carregue histórico por padrão: só chame `memory_ops(action="history")` para investigar evolução de decisões.
4. Feche o loop: ao resolver bug não-óbvio, encontrar gotcha ou receber regra de negócio, chame `remember` ancorando nos símbolos alterados.
5. Trate staleness: se `inspect_context` alertar memória `stale`, verifique o código atual e chame `memory_ops(action="confirm")` ou `action="supersede"`.

---

## 13. Estrutura de Diretórios

```text
syngraph/
├── pyproject.toml              # uv / pipx; extras: [vec, watch, docs, sql, office]
├── README.md
├── LICENSE                     # Apache-2.0
├── NOTICE                      # Créditos: Graphify (Apache-2.0/MIT) + Graft (Apache-2.0)
├── skill/
│   └── SKILL.md                # Skill única: Claude Code, Codex, Cursor, Gemini CLI
├── src/
│   └── syngraph/
│       ├── __init__.py
│       ├── cli.py              # init, index, query, remember, stale, sync, view, setup, mcp
│       ├── config.py           # .syngraph/config.toml, budgets de tokens, ignore rules
│       ├── storage/
│       │   ├── db.py           # Conexão SQLite (WAL, ATTACH), FTS5, sqlite-vec
│       │   ├── structure.sql   # Schema do structure.db
│       │   ├── memory.sql      # Schema do memory.db
│       │   └── sync_jsonl.py   # Export/import incremental .syngraph/memories.jsonl
│       ├── git_bridge/
│       │   ├── diff.py         # pygit2: diff incremental, branch atual, worktrees
│       │   └── hooks.py        # post-commit, post-checkout, post-merge
│       ├── ast_engine/
│       │   ├── detect.py       # Descoberta de arquivos (.syngraphignore / .gitignore)
│       │   ├── extract.py      # Tree-sitter (~40 linguagens) + extrator .ipynb
│       │   ├── graph_ops.py    # Shortest path, vizinhança, comunidades, god nodes
│       │   └── staleness.py    # signature_hash vs body_hash; marca stale/needs_review
│       ├── memory_engine/
│       │   ├── retriever.py    # FTS5 + BGE-M3 sparse + dense + RRF + gating
│       │   ├── embeddings.py   # BGE-M3 via FlagEmbedding; autodetect CUDA/MPS/CPU
│       │   └── lifecycle.py    # store, supersede, revalidate, archive
│       ├── agents/
│       │   ├── claude_hooks.py # Dispatcher unificado: session_start, prompt_recall, hook_guard
│       │   └── mcp_server.py   # fastmcp: 6 tools consolidadas
│       └── viewer/
│           └── server.py       # UI web local: camadas Estrutura, Memórias, Histórico
└── tests/
    ├── test_incremental_git.py
    ├── test_staleness_levels.py    # testa signature_hash vs body_hash
    ├── test_hybrid_retrieval.py    # FTS5 vs sparse vs dense vs RRF
    ├── test_notebook_extract.py
    └── test_mcp_budget.py
```

---

## README.md — SynGraph

**Grafo estrutural de código + Memória episódica versionada + Embeddings locais multi-representação para agentes de código.**

O SynGraph une em uma única ferramenta local-first duas abordagens que reduzem desperdício de tokens e retrabalho em agentes de IA:

**Mapa Estrutural** — parsing determinístico local via Tree-sitter (~40 linguagens, incluindo `.ipynb`), conectando funções, classes, imports, schemas SQL e documentação em um grafo consultável. Zero tokens de LLM para código.

**Memória Persistente Versionada** — registro local de decisões arquiteturais, correções de bugs, armadilhas e regras de negócio, com versionamento temporal, filtro por confiança e detecção automática de obsolescência ancorada no Git.

---

### Por que não usar os dois projetos originais separados

Usar Graphify + Graft separados resolve parte do problema mas cria redundância: dois bancos, dois parsers, dois servidores MCP, duas skills e hooks duplicados disputando o prompt do agente. O SynGraph consolida tudo em 2 SQLites especializados, 1 pipeline incremental ligado ao Git, 1 servidor MCP com 6 tools e 1 Skill.

---

### O diferencial: Memória ancorada no Grafo + Git

Em vez de memórias soltas em texto, cada aprendizado fica ancorado aos nós reais do código e ao commit/branch em que foi criado.

**Resposta 2 em 1:** uma consulta devolve quem chama a função *e* as decisões históricas sobre ela.

**Zero memória podre silenciosa:** quando um commit altera a assinatura de um símbolo, as memórias ancoradas nele recebem `stale` automaticamente. Mudança apenas no corpo recebe `needs_review` — alerta mais suave para refatorações rotineiras.

**Histórico preservado:** versões antigas ficam intactas com arestas `SUPERSEDES`. Carregadas apenas sob demanda.

---

### Embeddings Locais — Zero Tokens Externos

| Operação | Tokens consumidos |
|---|---|
| Indexação de código (Tree-sitter) | Zero |
| Indexação de notebooks (.ipynb) | Zero |
| Geração de embeddings (BGE-M3) | Zero |
| Busca no grafo (query_brain, inspect_context) | Zero |
| Injeção via hook (UserPromptSubmit, match STRONG) | ~100–300 tokens |
| Extração semântica de docs/PDFs | Depende do backend configurado |

O BGE-M3 é o padrão por três razões além do custo zero: multi-representação simultânea (dense semântico + sparse léxico-neural em uma passagem), multilingual nativo (PT-BR + inglês sem degradação), e contexto de 8192 tokens sem truncamento de funções longas. Detecta automaticamente CUDA → MPS → CPU sem configuração.

---

### Modos de Operação

**Modo Leve** (`--no-vec`): Tree-sitter + FTS5 apenas. Zero download adicional, funciona imediatamente. Busca por nome de símbolo excelente; busca semântica vaga comprometida.

**Modo Padrão** (sem flags): Tree-sitter + FTS5 + BGE-M3 (dense + sparse). Download único de ~285MB na primeira execução. GPU usada automaticamente se disponível.

**Modo Time** (`--mode team`): igual ao padrão com export automático de memórias para `.syngraph/memories.jsonl` via `post-commit`. Requer opt-in explícito — decisão de compartilhamento deve ser intencional.

---

### Instalação

```bash
# Base: Tree-sitter + SQLite + BGE-M3 + MCP + CLI
uv tool install syngraph

# Com file watcher e suporte a docs/PDFs
uv tool install "syngraph[vec,watch,docs]"

# Modo leve sem embeddings (apenas FTS5)
uv tool install syngraph --no-vec
```

---

### Início Rápido

```bash
# Inicializa .syngraph/, indexa via Tree-sitter, baixa BGE-M3 (uma vez)
syngraph init

# Instala git hooks incrementais
syngraph hooks git install

# Configura Claude Code (MCP + Skill + Hooks)
syngraph setup claudecode

# Outros agentes
syngraph setup codex
syngraph setup cursor
syngraph setup gemini
syngraph setup antigravity
```

---

### Comandos CLI

| Comando | O que faz |
|---|---|
| `syngraph init` | Inicializa os dois bancos e indexa o repositório atual |
| `syngraph index [--full\|--diff]` | Atualiza o grafo AST incrementalmente via git diff |
| `syngraph query "<texto ou símbolo>"` | Busca híbrida no terminal |
| `syngraph remember` | Registra manualmente decisão, correção ou restrição |
| `syngraph stale` | Lista memórias `stale` e `needs_review` pendentes |
| `syngraph sync export\|import` | Exporta/importa `.syngraph/memories.jsonl` |
| `syngraph view` | Abre visualizador web local (Estrutura / Memórias / Histórico) |
| `syngraph setup <agente>` | Configura integração para o agente especificado |
| `syngraph mcp` | Inicia servidor MCP (usado automaticamente pelo agente) |

---

### Compatibilidade por Agente

| Feature | Claude Code | Codex | Cursor | Gemini CLI | Antigravity |
|---|---|---|---|---|---|
| Skill `/syngraph` | ✓ | ✓ | ✓ | ✓ | ✓ |
| MCP (6 tools) | ✓ | ✓ | ✓ | ✓ | ✓ |
| `SessionStart` hook | ✓ | — | — | ✓ | — |
| `UserPromptSubmit` hook | ✓ | — | — | — | — |
| `PreToolUse` hook-guard | ✓ | — | — | ✓ | — |
| `AGENTS.md` instruction | — | ✓ | — | — | ✓ |
| Cursor rules | — | — | ✓ | — | — |
| Atualização incremental por git | ✓ | ✓ | ✓ | ✓ | ✓ |

---

### Versionamento de Memórias

| Camada | Estratégia | Localização | Vai para o Git? |
|---|---|---|---|
| Grafo Estrutural (AST) | Espelho do HEAD por branch e file_hash | `.syngraph/structure.db` | Não — cache reconstruível |
| Memórias e Decisões | Append-only com SUPERSEDES | `.syngraph/memory.db` | Opcional (< 10MB: commit direto; maior: via memories.jsonl) |
| Configuração e Skill | Regras de ignore, orçamento de tokens | `.syngraph/config.toml` + `.claude/` | Sim — recomendado para o time |

---

### Créditos e Licença

Inspirado pela união dos conceitos de duas ferramentas open-source: **Graphify** (Graphify-Labs, Apache-2.0 / MIT) e **Graft** (AEndrix03, Apache-2.0). Distribuído sob **Apache-2.0** (ver `LICENSE` e `NOTICE`).