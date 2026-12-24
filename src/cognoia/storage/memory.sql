PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Memórias episódicas versionadas (append-only, nunca destruídas)
CREATE TABLE IF NOT EXISTS memories (
    id              TEXT PRIMARY KEY,   -- ULID estável
    kind            TEXT NOT NULL,      -- 'decision' | 'bugfix' | 'gotcha' | 'constraint' | 'notebook_finding' | 'session_summary'
    scope           TEXT NOT NULL DEFAULT 'symbol',  -- 'symbol' | 'module' | 'global'
    title           TEXT NOT NULL,
    body            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',  -- 'active' | 'stale' | 'needs_review' | 'superseded'
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes_id   TEXT REFERENCES memories(id),
    branch          TEXT NOT NULL,
    commit_sha      TEXT,
    created_at      TEXT NOT NULL,
    revalidated_at  TEXT,
    topic_key       TEXT,               -- chave estável de tópico (ex.: 'architecture/auth-model'); agrupa versões
    author          TEXT                -- agente que gravou (COGNOIA_AGENT ou nome do cliente MCP); NULL = desconhecido
);

-- Ancoragem memória <-> nó estrutural ou arquivo
CREATE TABLE IF NOT EXISTS memory_links (
    memory_id   TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    target_id   TEXT NOT NULL,   -- code_nodes.id OU files.path / files.id
    target_kind TEXT NOT NULL,   -- 'node' | 'file'
    relation    TEXT NOT NULL DEFAULT 'ABOUT',  -- 'ABOUT' | 'FIXED_IN' | 'CONSTRAINS' | 'OBSERVED_IN'
    cite        TEXT,            -- linhas citadas: '<n>:<hash>', separadas por espaço; NULL = símbolo inteiro (ADR-095)
    PRIMARY KEY (memory_id, target_id, relation)
);

-- Índices críticos
CREATE INDEX IF NOT EXISTS idx_memories_status_branch
    ON memories(status, branch);
CREATE INDEX IF NOT EXISTS idx_links_target
    ON memory_links(target_id, relation);
CREATE INDEX IF NOT EXISTS idx_links_memory
    ON memory_links(memory_id);
