# SynGraph

**Grafo estrutural de código + Memória episódica versionada + Embeddings locais multi-representação para agentes de código.**

O SynGraph une em uma única ferramenta local-first duas abordagens que reduzem desperdício de tokens e retrabalho em agentes de IA:

- **Mapa Estrutural** — parsing determinístico local via Tree-sitter (~40 linguagens, incluindo `.ipynb`), conectando funções, classes, imports, schemas SQL e documentação em um grafo consultável. Zero tokens de LLM para código.
- **Memória Persistente Versionada** — registro local de decisões arquiteturais, correções de bugs, armadilhas e regras de negócio, com versionamento temporal (`supersedes_id`), filtro por confiança e detecção automática de obsolescência ancorada no Git (`stale` vs `needs_review`).

---

## Modos de Operação

- **Modo Leve (`--no-vec`)**: Tree-sitter + FTS5 apenas. Zero download adicional, funciona imediatamente.
- **Modo Padrão**: Tree-sitter + FTS5 + BGE-M3 local (dense + sparse, dimensão nativa `1024` configurável em `.syngraph/config.toml`).
- **Modo Time (`--mode team`)**: igual ao padrão com export incremental de memórias para `.syngraph/memories.jsonl`.

---

## Instalação (Desenvolvimento)

```bash
uv sync --extra dev
```

Extras opcionais definidos em `pyproject.toml`: `vec`, `watch`, `docs`, `sql`, `mcp`, `viewer`.

---

## Início Rápido

```bash
# Inicializa .syngraph/ e indexa o repositório atual
syngraph init --no-vec

# Atualiza o grafo incrementalmente via git diff
syngraph index --diff

# Consulta símbolos e memórias
syngraph query "refresh_token"

# Registra uma decisão ou gotcha ancorada a um símbolo
syngraph remember --kind constraint --title "Validar tenant" --body "Sempre validar tenant antes de refresh_token" --target "main:src/auth.py::refresh_token"

# Lista memórias stale ou needs_review
syngraph stale

# Exporta/importa memórias para versionamento em equipe
syngraph sync export
syngraph sync import

# Instala git hooks incrementais
syngraph hooks git install

# Configura agentes (claudecode | codex | cursor | gemini | antigravity)
syngraph setup claudecode

# Abre o visualizador web local (Estrutura / Memórias / Histórico)
syngraph view
```

### Servidor MCP (6 Tools Consolidadas)

Iniciado automaticamente pelos agentes via `syngraph mcp`:
`inspect_context`, `query_brain`, `trace_path`, `graph_overview`, `remember`, `memory_ops`.

---

## Créditos e Licença

Inspirado pela união dos conceitos de duas ferramentas open-source: **Graphify** (Graphify-Labs, Apache-2.0 / MIT) e **Graft** (AEndrix03, Apache-2.0). Distribuído sob **Apache-2.0** (ver [LICENSE](LICENSE) e [NOTICE](NOTICE)).
