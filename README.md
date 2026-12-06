# SynGraph

**Grafo estrutural de código + Memória episódica versionada + Embeddings locais multi-representação para agentes de código.**

O SynGraph une em uma única ferramenta local-first duas abordagens que reduzem desperdício de tokens e retrabalho em agentes de IA:

- **Mapa Estrutural** — parsing determinístico local via Tree-sitter (~40 linguagens, incluindo `.ipynb`), conectando funções, classes, imports, schemas SQL e documentação em um grafo consultável. Zero tokens de LLM para código.
- **Memória Persistente Versionada** — registro local de decisões arquiteturais, correções de bugs, armadilhas e regras de negócio, com versionamento temporal (`supersedes_id`), agrupamento por tópico (`topic_key`), filtro por confiança e detecção automática de obsolescência ancorada no Git (`stale` vs `needs_review`).

---

## Modos de Operação

- **Modo Leve (`--no-vec`)**: Tree-sitter + FTS5 apenas. Zero download adicional, funciona imediatamente.
- **Modo Padrão**: Tree-sitter + FTS5 + BGE-M3 local (dense + sparse, dimensão nativa `1024` configurável em `.syngraph/config.toml`).
- **Modo Time (`--mode team`)**: igual ao padrão com export incremental de memórias para `.syngraph/memories.jsonl` ou para chunks comprimidos em `.syngraph/chunks/`.

---

## Instalação (Desenvolvimento)

```bash
uv sync --extra dev
```

Extras opcionais definidos em `pyproject.toml`: `vec`, `watch`, `docs`, `sql`, `mcp`, `viewer`.

> Se você mover ou renomear a pasta do projeto, recrie o ambiente (`rm -rf .venv && uv sync --extra dev`): os scripts do `.venv` guardam o caminho absoluto antigo.

---

## Memory Protocol

Uma memória só é útil se a próxima sessão conseguir recuperá-la e agir sobre ela. Por isso o SynGraph define um formato canônico para o corpo de toda memória:

| Campo | Conteúdo |
|---|---|
| **What** | o que foi feito |
| **Why** | por que foi necessário |
| **Where** | onde no código (arquivos, símbolos) |
| **Learned** | a lição reutilizável |

O contrato completo de uso (quando salvar, como nomear tópicos, quando fazer handoff) está em [skill/SKILL.md](skill/SKILL.md), instalado nos agentes por `syngraph setup`.

### Tópicos (`topic_key`)

Um `topic_key` é uma chave estável como `architecture/auth-model` que agrupa um assunto que evolui com o tempo. Salvar uma memória com uma chave já existente substitui a versão anterior em vez de criar uma duplicata. Os dois mecanismos se complementam: `topic_key` agrupa, `supersedes_id` versiona dentro do grupo.

Para evitar fragmentação (`auth`, `authentication`, `auth-module`…), use `suggest-topic` antes de criar uma chave nova.

### Handoff de sessão

`session_summary` grava um resumo de fim de sessão com objetivo, descobertas, trabalho concluído, próximos passos e arquivos relevantes. No Claude Code, o hook `SessionStart` injeta o último handoff da branch atual no início da sessão seguinte, inclusive depois de uma compactação de contexto.

### Curadoria

Quando duas memórias sobre o mesmo assunto coexistem sem relação explícita, `compare` mostra as diferenças e `judge` registra o veredito: `supersedes`, `duplicate`, `related` ou `unrelated`.

---

## Início Rápido

```bash
# Inicializa .syngraph/ e indexa o repositório atual
syngraph init --no-vec

# Atualiza o grafo incrementalmente via git diff
syngraph index --diff

# Consulta símbolos e memórias
syngraph query "refresh_token"

# Registra uma memória no formato do Memory Protocol, ancorada a um símbolo e a um tópico
syngraph remember --kind constraint --title "Validar tenant" \
  --what "Validação de tenant adicionada antes do refresh" \
  --why "Tokens de outro tenant eram aceitos" \
  --where "src/auth.py::refresh_token" \
  --learned "Sempre validar tenant antes de refresh_token" \
  --topic "architecture/auth-model" \
  --target "main:src/auth.py::refresh_token"

# Lista memórias stale ou needs_review
syngraph stale

# Exporta/importa memórias para versionamento em equipe
syngraph sync export                  # JSONL legível (.syngraph/memories.jsonl)
syngraph sync export --format chunks  # chunks gzip append-only (.syngraph/chunks/), sem conflitos de merge
syngraph sync import                  # importa JSONL e chunks, se existirem

# Instala git hooks incrementais
syngraph hooks git install

# Configura agentes (claudecode | codex | cursor | gemini | antigravity)
syngraph setup claudecode

# Abre o visualizador web local (Estrutura / Memórias / Histórico)
syngraph view
syngraph view --export grafo.html     # exporta HTML estático (ou .svg)
```

### Curadoria e handoff pela CLI

```bash
syngraph memory topics                                # lista os tópicos existentes
syngraph memory suggest-topic "modelo de auth" -k decision
syngraph memory compare <id_a> <id_b>
syngraph memory judge <vencedora> <perdedora> --verdict supersedes
syngraph memory handoff --goal "Migrar auth" --done "..." --next "..." --file src/auth.py
syngraph memory handoff                               # mostra o último handoff
```

### Diagnóstico (`syngraph doctor`)

```bash
syngraph doctor            # diagnóstico do grafo (ciclos, hubs) + saúde operacional
syngraph doctor --health   # só a saúde operacional
syngraph doctor --fix      # aplica reparos seguros
```

A verificação de saúde cobre integridade do SQLite, migração do schema (útil depois de um `git pull`), divergência do índice FTS5, memórias e vínculos órfãos e tópicos com versões em conflito. `--fix` reconstrói o FTS e corrige âncoras vindas de outras branches.

### Servidor MCP (7 tools consolidadas)

Iniciado automaticamente pelos agentes via `syngraph mcp`:

| Tool | Função |
|---|---|
| `inspect_context` | contexto de um símbolo e seus vizinhos |
| `query_brain` | busca em símbolos e memórias |
| `trace_path` | caminho entre dois símbolos |
| `graph_overview` | `stats`, `hubs`, `clusters`, `diagnostics`, `health` |
| `remember` | salva memória com `what`/`why`/`where`/`learned` e `topic_key` |
| `session_summary` | handoff de fim de sessão |
| `memory_ops` | `history`, `confirm`, `supersede`, `topics`, `suggest_topic`, `compare`, `judge` |

---

## Créditos e Licença

Inspirado pela união dos conceitos de duas ferramentas open-source: **Graphify** (Graphify-Labs, Apache-2.0 / MIT) e **Graft** (AEndrix03, Apache-2.0). O Memory Protocol, o handoff de sessão, os tópicos e a curadoria de memórias adaptam conceitos do **Engram** (Gentleman-Programming). Distribuído sob **Apache-2.0** (ver [LICENSE](LICENSE) e [NOTICE](NOTICE)).
