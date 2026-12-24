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
    kind            TEXT NOT NULL,     -- 'file' | 'class' | 'function' | 'method' | 'interface' | 'enum' | 'constant' | 'table' | 'doc_section' | 'notebook_cell'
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
    edge_type   TEXT NOT NULL,       -- 'CALLS' | 'IMPORTS' | 'INHERITS' | 'IMPLEMENTS' | 'DOCUMENTS' | 'QUERIES' | 'CELL_USES'
    confidence  TEXT NOT NULL DEFAULT 'EXTRACTED',  -- 'EXTRACTED' | 'INFERRED'
    source      TEXT NOT NULL DEFAULT 'ast',         -- 'ast' | 'import_resolver' | 'manual' | 'llm_inferred'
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

-- FTS5 não indexa colunas: apagar por entity_id lê a tabela inteira (segundos por arquivo num
-- kernel). O mapa leva cada entidade direto ao rowid da sua linha em search_fts (ADR-068).
CREATE TABLE IF NOT EXISTS search_fts_ids (
    rid          INTEGER PRIMARY KEY,
    entity_type  TEXT NOT NULL,
    entity_id    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_search_fts_ids_entity ON search_fts_ids(entity_type, entity_id);

-- rowids of vec_dense (vec0) rows by entity: vec0 has no index on its metadata columns (ADR-069)
CREATE TABLE IF NOT EXISTS vec_dense_ids (
    rid          INTEGER PRIMARY KEY,
    entity_type  TEXT NOT NULL,
    entity_id    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vec_dense_ids_entity ON vec_dense_ids(entity_type, entity_id);

-- Embeddings sparse (BGE-M3 sparse output, formato compacto)
CREATE TABLE IF NOT EXISTS vec_sparse (
    entity_id    TEXT NOT NULL,
    entity_type  TEXT NOT NULL,
    tokens       TEXT NOT NULL,  -- JSON: {"token": weight, ...}
    PRIMARY KEY (entity_id, entity_type)
);

-- Chave dos vetores de código (ADR-052): hash do texto exato enviado ao modelo + modelo +
-- dimensão. Mesmo texto = mesmo vetor: o símbolo que não mudou (ou foi movido, ou existe
-- igual em outra branch) reaproveita o vetor em vez de ser recodificado.
CREATE TABLE IF NOT EXISTS vec_keys (
    entity_id  TEXT PRIMARY KEY,
    text_key   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vec_keys_key ON vec_keys(text_key);

-- Telemetria local de consumo e economia estimada de tokens (zero impacto no Git)
CREATE TABLE IF NOT EXISTS telemetry_events (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type        TEXT NOT NULL,
    tokens_delivered  INTEGER NOT NULL DEFAULT 0,
    baseline_tokens   INTEGER NOT NULL DEFAULT 0,
    tokens_saved_est  INTEGER NOT NULL DEFAULT 0,
    gated_skip        INTEGER NOT NULL DEFAULT 0,
    guard_redirect    INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

-- Índices críticos para performance
CREATE INDEX IF NOT EXISTS idx_files_branch_path
    ON files(branch, path);
CREATE INDEX IF NOT EXISTS idx_nodes_branch_file
    ON code_nodes(branch, file_id);
-- Sem branch na frente: o DELETE por file_id de replace_file_nodes e a cascata de files(id)
-- varriam code_nodes inteira a cada arquivo (quadrático; horas num kernel).
CREATE INDEX IF NOT EXISTS idx_nodes_file
    ON code_nodes(file_id);
CREATE INDEX IF NOT EXISTS idx_nodes_community
    ON code_nodes(community_id);
CREATE INDEX IF NOT EXISTS idx_nodes_name
    ON code_nodes(name, branch);
CREATE INDEX IF NOT EXISTS idx_edges_src ON code_edges(src_id);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON code_edges(dst_id);
CREATE INDEX IF NOT EXISTS idx_telemetry_event_type ON telemetry_events(event_type);

-- Uso de memórias pelo agente (local, fora do Git): base para medir importância no futuro
CREATE TABLE IF NOT EXISTS memory_events (
    memory_id   TEXT NOT NULL,
    event       TEXT NOT NULL,   -- 'surfaced' | 'confirmed' | 'superseded' | 'judged_<verdict>' | 'verified'
    source      TEXT NOT NULL,   -- 'session_start' | 'prompt_recall' | 'query_brain' | 'inspect_context' | 'memory_ops' | 'cli'
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_events_memory ON memory_events(memory_id, event);

-- Metadados do cache (ex.: versão do formato do índice, para reindexar sozinho quando as regras mudam)
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Onde cada arquivo toca dados e IA (ADR-050): tabelas e índices criados/lidos/escritos,
-- modelos de IA citados e bibliotecas de IA/banco importadas. Some com o arquivo (CASCADE).
CREATE TABLE IF NOT EXISTS data_refs (
    file_id   INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    node_id   TEXT NOT NULL,    -- símbolo que contém a linha (ou o nó do arquivo)
    kind      TEXT NOT NULL,    -- 'store' | 'model' | 'library'
    name      TEXT NOT NULL,
    op        TEXT NOT NULL,    -- store: 'create' | 'read' | 'write'; model: 'use'; library: 'import'
    line      INTEGER,
    engine    TEXT,             -- store: table, view, fts5, vec0, pgvector, chroma...; model: chat | embedding | rerank; library: categoria
    detail    TEXT,             -- modelo: provedor; biblioteca: módulo; create: início do comando
    dim       INTEGER
);
CREATE INDEX IF NOT EXISTS idx_data_refs_file ON data_refs(file_id);

-- Chamadas `x.foo()` sem destino, embora o grafo tenha um `foo` (ADR-090): o tipo de `x` não está
-- escrito no código. Separa "ninguém chama" de "não deu para saber".
CREATE TABLE IF NOT EXISTS unlinked_calls (
    file_id  INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    name     TEXT NOT NULL,
    calls    INTEGER NOT NULL,   -- funções do arquivo que fazem essa chamada
    PRIMARY KEY (file_id, name)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_unlinked_calls_name ON unlinked_calls(name);
