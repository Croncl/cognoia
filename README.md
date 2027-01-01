# Cognoia

**Português** · [English](README.en.md) · [简体中文](README.zh-CN.md)

**Grafo estrutural de código + Memória episódica versionada + Embeddings locais multi-representação para agentes de código.**

O Cognoia une em uma única ferramenta local-first ferramentas para agentes de IA trabalharem com menos retrabalho:

- **Mapa Estrutural** — parsing determinístico local via Tree-sitter (~40 linguagens, incluindo `.ipynb`), conectando funções, classes, imports, schemas SQL e documentação em um grafo consultável. Zero tokens de LLM para código.
- **Documentos sob demanda** — Markdown, texto, RST e PDF viram trechos de ~600 tokens ligados ao código que citam; o agente busca só o trecho que importa em vez de ler o manual inteiro (`cognoia digest`).
- **Memória Persistente Versionada** — registro local de decisões arquiteturais, correções de bugs, armadilhas e regras de negócio, com versionamento temporal (`supersedes_id`), agrupamento por tópico (`topic_key`), filtro por confiança e detecção automática de obsolescência ancorada no Git (`stale` vs `needs_review`).

**O que foi medido até agora:** o ganho claro é lembrar, numa sessão nova, o que foi decidido em outra; com muitas decisões acumuladas, gastando menos que um `NOTAS.md`. Na busca de código, o benchmark não mostrou economia de tokens. Veja [quando vale a pena](#quando-vale-a-pena).

---

## Modos de Operação

- **Modo Leve (`--no-vec`)**: Tree-sitter + FTS5 apenas. Zero download adicional, funciona imediatamente.
- **Modo Padrão**: Tree-sitter + FTS5 + BGE-M3 local (dense + sparse, dimensão nativa `1024` configurável em `.cognoia/config.toml`).
- **Modo Time (`--mode team`)**: igual ao padrão com export incremental de memórias para `.cognoia/memories.jsonl` ou para chunks comprimidos em `.cognoia/chunks/`.

---

## Guia de comandos

O resumo de cada passo. Os detalhes estão nas seções seguintes.

**1. Instalar o Cognoia na máquina (uma vez)**

```bash
uv tool install "cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia"   # CPU; [vec] para GPU, sem extra de busca = só texto
cognoia --help                                                                      # confirma que está no PATH
```

**2. Ativar num projeto (uma vez por projeto)**

```bash
cd /caminho/do/projeto
cognoia init                # indexa, configura o Claude Code (MCP + skill + hooks) e instala os git hooks
cognoia init --no-vec       # o mesmo, em modo leve (sem busca vetorial)
cognoia doctor              # confere se está tudo certo
```

Depois do `init`, abra uma **sessão nova** do agente na pasta do projeto e aprove o servidor MCP `cognoia` quando ele perguntar.

**3. Ligar os agentes**

O `cognoia init` já configura o Claude Code. Para os outros, rode um `setup` por agente, na pasta do projeto:

| Agente | Comando | O que é gravado | Depois |
|---|---|---|---|
| Claude Code | `cognoia setup claudecode` | `.mcp.json`, skill, hooks, bloco no `CLAUDE.md`, `/cg` | sessão nova; aprove o MCP e confira com `/mcp` |
| Codex | `cognoia setup codex` | `.codex/config.toml` (com `COGNOIA_AGENT=codex`), skill, bloco no `AGENTS.md` | confie no projeto no Codex |
| Qwen Code | `cognoia setup qwen` | `.qwen/settings.json` (MCP com `COGNOIA_AGENT=qwen` + hooks), skill, `AGENTS.md` | aprove os hooks na primeira sessão interativa |
| Roo Code | `cognoia setup roo` | `.roo/mcp.json` (com `COGNOIA_AGENT=roo`), `.roo/rules/cognoia.md` | recarregue a janela do editor |
| Cline | `cognoia setup cline` | `.clinerules/cognoia.md` e uma entrada `cognoia-<pasta>` no arquivo global de MCP do Cline (`~/.cline/data/settings/cline_mcp_settings.json`), com `COGNOIA_AGENT=cline` | abra o Cline uma vez antes do setup (o arquivo global só é escrito se a pasta dele existir) |
| Continue | `cognoia setup continue` | `.continue/mcpServers/cognoia.yaml` (com `COGNOIA_AGENT=continue`), `.continue/rules/cognoia.md` | recarregue a janela do editor; as tools MCP só aparecem no modo Agent |
| Cursor, Gemini CLI, Antigravity | `cognoia setup cursor` / `gemini` / `antigravity` | ver [Outros agentes](#outros-agentes) | sessão nova |

Os arquivos de MCP guardam o caminho absoluto do projeto: mantenha-os fora do Git e rode o `setup` de novo se a pasta mudar de lugar. `cognoia uninstall` desfaz tudo (com backup das memórias).

**4. Atualizar o Cognoia e refazer as análises**

Um comando atualiza o próprio Cognoia e todos os projetos desta máquina, perguntando antes de cada passo (ADR-085):

```bash
cognoia upgrade                              # comando + todos os projetos registrados pelo init
cognoia upgrade --scan ~/Projetos            # também acha projetos ativados antes do registro existir
cognoia upgrade --dry-run                    # só mostra o que faria
cognoia upgrade --source github --yes        # reinstala do GitHub, sem perguntas
cognoia upgrade --no-tool -p ~/Projetos/app  # só refaz um projeto, sem mexer no comando
```

Instalação editável: `git pull --ff-only` no checkout e `uv tool install --force -e`. Instalação pelo GitHub: reinstala de lá. Os extras instalados são mantidos. Cada projeto é refeito com o `cognoia init` novo: configura os agentes de `setup_agents` (abaixo) e só reinstala Git hooks onde eles já existiam. No fim, reabra as sessões dos agentes.

**Configuração da máquina, para todos os projetos (ADR-087).** Agentes, executores do questboard e a GPU são da máquina, não do projeto. Coloque-os em `~/.config/cognoia/config.toml`. Cada projeto herda essa configuração, e o `.cognoia/config.toml` do projeto vence chave a chave. `[quest_agents]` e `[quest_roles]` se juntam por nome.

```toml
questboard = true
quest_exclusive = "gpu"                                      # um executor local por vez (ADR-084)
setup_agents = ["claudecode", "codex", "qwen", "roo", "continue"]  # o init configura em todo projeto

[quest_agents.codex]
cmd = "codex exec --sandbox workspace-write -"
```

Só essas chaves da máquina valem ali (`questboard`, `quest_agent_cmd`, `quest_timeout_min`, `quest_context_tokens`, `quest_exclusive`, `quest_lead`, `quest_cross_review`, `review_memories_from`, `setup_agents`, `quest_roles`, `quest_agents`). O `quest_test_cmd` fica em cada projeto. Os arquivos locais dos agentes (`.mcp.json`, `.codex/config.toml` etc.) entram no `.gitignore` do projeto.

Passo a passo, se preferir:

```bash
uv tool upgrade cognoia      # nova versão do comando (instalação editável: uv tool install --force -e ".[mcp,viewer,onnx]")
cd /caminho/do/projeto
cognoia init                 # mantém config e memórias; atualiza índice, skills, hooks e MCP dos agentes já configurados
cognoia doctor --fix         # confere e conserta o banco, se precisar
cognoia index --full         # só se quiser reconstruir o grafo do zero
cognoia stale                # memórias que a mudança de código pode ter deixado velhas
```

Se a forma de indexar mudou na versão nova, o índice é reconstruído sozinho no primeiro `init` ou `index`. Num computador novo, faça os passos 1 e 2: as memórias versionadas (`.cognoia/memory.db`) vêm junto com o `git clone`/`git pull`.

**5. Incluir agentes no quadro de missões e delegar**

O questboard é o quadro de missões que um agente (ou você) posta e outros fazem. O destino de cada missão é o nome do agente: `local`, `codex`, `roo`, `cline`...

```bash
# postar
cognoia quest post "Tipar X em foo.py" --to local -t src/foo.py -a "linha ~40: anotar o retorno; ruff limpo"
cognoia quest board                         # ver o quadro

# executores sem interface (rodam sozinhos numa worktree por missão)
cognoia quest run --to local --watch        # modelo local (quest_agent_cmd no .cognoia/config.toml)
cognoia quest run --to codex --watch        # Codex ([quest_agents.codex] no config.toml)

# agentes de chat (Roo Code, Cline, Claude Code...): pelo MCP
#   peça no chat: "pegue a próxima missão" → claim → worktree quest/Q-NNN → commit → submit

# revisar (nunca a própria missão) e integrar
cognoia quest show Q-007
cognoia quest approve Q-007 --note "ok"     # ou: cognoia quest reject Q-007 --note "o que falta"
git merge quest/Q-007 && cognoia quest clean Q-007 --delete-branch
```

Para delegar do Claude Code a terminais do Cline, siga o [passo a passo](#delegar-do-claude-code-aos-terminais-do-cline-passo-a-passo).

Para incluir um executor sem interface novo, adicione `[quest_agents.<nome>]` com o `cmd` no `.cognoia/config.toml` e rode `cognoia quest run --to <nome>`. Para um agente de chat, o `cognoia setup <agente>` já basta. Detalhes em [Questboard](#questboard-missões-entre-agentes).

---

## Instalação (Desenvolvimento)

```bash
uv sync --extra dev
```

Extras opcionais definidos em `pyproject.toml`: `onnx` (BGE-M3 int8 na CPU, sem `torch`), `vec` (`FlagEmbedding` + `torch`), `watch`, `docs`, `sql`, `mcp`, `viewer`.

> Se você mover ou renomear a pasta do projeto, recrie o ambiente (`rm -rf .venv && uv sync --extra dev`): os scripts do `.venv` guardam o caminho absoluto antigo.

---

## Usando com o Claude Code

### 1. Instalar o comando `cognoia` (uma vez por máquina)

O Claude Code executa o comando `cognoia` do PATH, então ele precisa estar instalado globalmente.

**Para usar** (direto do GitHub, sem clonar):

```bash
uv tool install "cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia"
# busca vetorial na CPU (ONNX int8, sem torch, ~0,65 GB). Alternativas:
# com GPU (FlagEmbedding + torch, ~6,5 GB, ~2 pontos a mais de acerto): "cognoia[mcp,viewer,vec] @ git+https://github.com/Croncl/cognoia"
# sem vetores, só busca por texto (FTS5): "cognoia[mcp,viewer] @ git+https://github.com/Croncl/cognoia"
cognoia --help                                  # confirma que está no PATH
```

Para atualizar depois: `uv tool upgrade cognoia`. 

**Para desenvolver** (a partir de um clone):

```bash
cd /caminho/do/cognoia
uv tool install --force -e ".[mcp,viewer,vec]"   # ou [onnx] para a versão leve sem torch
```

O `-e` (editável) faz o comando usar o código desta pasta, então alterações no código valem na hora. **Se você mover ou renomear a pasta, rode o `uv tool install` de novo.**

### 2. Ativar em um projeto (uma vez por projeto)

Na pasta do projeto que o Claude vai trabalhar, **um comando só**:

```bash
cognoia init --no-vec          # modo leve; sem --no-vec já liga a busca vetorial
```

Ele faz tudo o que pode sozinho:

- indexa o código (`.cognoia/`) e acrescenta ao `.gitignore` os arquivos locais do Cognoia;
- configura o Claude Code (skill, servidor MCP e hooks), o mesmo que `cognoia setup claudecode`;
- instala os git hooks, que mantêm o índice atualizado depois de commits e checkouts.

O Cognoia detecta sozinho uma GPU NVIDIA (CUDA) ou Apple (MPS). Sem nenhuma das duas, os embeddings rodam na CPU em lotes pequenos e em blocos de 512 símbolos gravados um a um, então o pico de RAM fica em torno de 3 GB qualquer que seja o tamanho do repositório. O lote é de 16 trechos com 8 GB ou mais de RAM livre, de 8 com 4 GB e de 4 abaixo disso. Para não travar o editor, o Cognoia usa metade dos núcleos que o processo pode usar (respeitando afinidade de CPU e limites de container). Dá para ajustar com `COGNOIA_EMBED_BATCH` (tamanho do lote) e `COGNOIA_EMBED_THREADS` (threads da CPU).

A leitura dos arquivos (tree-sitter) roda em paralelo quando há 200 arquivos ou mais para processar, com até 8 processos (núcleos − 1). O resultado é o mesmo da leitura em série. Se o sistema não deixar criar processos, o Cognoia segue em série sozinho. Ajuste com `COGNOIA_INDEX_WORKERS` (`1` desliga o paralelismo). Medido na pasta `kernel/` do Linux: 30,4 s com 1 processo, 21,1 s com 8 ([ADR-058](DECISIONS.md)). A busca de imports também ficou mais leve: ela pula as partes da árvore sintática que não podem conter um import (por exemplo, o corpo de uma função C sem `#include`) e dá os mesmos imports. Em 8,5 mil arquivos do kernel, caiu de 18 s para 0,4 s ([ADR-068](DECISIONS.md)).

Em repositórios enormes (o kernel do Linux tem 97 mil arquivos), o grafo é gravado em blocos de 500 arquivos. Se a indexação cair no meio, o que já foi gravado fica no banco, e o próximo `cognoia index` (ou `cognoia sources update`) continua de onde parou: os arquivos já gravados são pulados (só relidos para ligar as arestas) e só o resto é gravado, sem um arquivo WAL de gigabytes e sem perder tudo. Gravar cada arquivo também deixou de varrer a tabela de símbolos inteira, o que fazia o ingest desacelerar à medida que crescia; num subconjunto do kernel, um `--full` por cima do índice existente caiu de ~120 s para 30 s. O kernel inteiro (79 mil arquivos indexáveis, 1,08 milhão de símbolos, 3,3 milhões de ligações) agora indexa do zero em 9 minutos e meio, com pico de 5,6 GB de memória; antes não terminava ([ADR-070](DECISIONS.md), [ADR-071](DECISIONS.md)). Reindexar arquivos já gravados também ficou barato: a busca lexical (FTS5) apaga a linha antiga direto pela posição, em vez de ler a tabela inteira. Num subconjunto do kernel com 94 mil símbolos, reindexar 500 arquivos alterados caiu de 83 s para 49 s, e um `--full` por cima do índice existente custa o mesmo que num banco vazio. O SQLite também ganhou um cache de 64 MB por conexão (antes 2 MB), o que tirou mais 13% do índice completo ([ADR-068](DECISIONS.md)). Gravar vetores numa pasta grande também deixou de varrer a tabela de vetores a cada símbolo: com 50 mil vetores, cada um custava ~200 ms e agora custa ~2 ms ([ADR-069](DECISIONS.md)). Bancos de versões antigas são convertidos sozinhos na primeira abertura; `cognoia doctor --fix` refaz essa conversão se algo sair do lugar.

No fim mostra um **Status**: ✓ para o que está pronto e **!** para o que só você pode fazer, com o comando exato. Por exemplo:

```
Status
 ✓ Index ready: 1199 symbols.
 ✓ Agent setup up to date: claudecode (skill, MCP server, hooks).
 ✓ Git hooks installed: the index updates by itself after commits and checkouts.
 ! Add to .gitignore (they hold this machine's paths): .mcp.json, .claude/settings.json
 ! Open a NEW Claude Code session in this folder (in VS Code/VSCodium: close and reopen ...) and check with /mcp ...
 ! Recommended: semantic search (1199 symbols: text search starts to miss; Portuguese names: ...). Run: cognoia init --mode standard ...
```

Em modo leve, o Status analisa o projeto e **recomenda ou não** a busca vetorial: recomenda a partir de 500 símbolos, com muita documentação ou notebooks, ou com nomes em português (a busca semântica liga português e inglês); senão diz que o modo leve basta.

Opções: `--agent codex|cursor|gemini|antigravity|qwen|roo|cline` (outro agente) ou `--agent none` (nenhum), e `--no-git-hooks`.

**Para atualizar, rode `cognoia init` de novo.** Num projeto já ativado ele mantém o `config.toml` e as memórias, muda só as opções que você passar, atualiza o índice, renova a skill e os hooks dos agentes já configurados e os git hooks. Se a forma de indexar mudou na versão nova do Cognoia, o índice é reconstruído sozinho, inclusive pelo `cognoia index` e pelos git hooks.

Para o Claude Code, são criadas cinco coisas no projeto:

| Arquivo | Para quê |
|---|---|
| `.mcp.json` | registra o servidor MCP `cognoia` (as 8 tools) |
| `.claude/settings.json` | hooks `SessionStart`, `UserPromptSubmit` e `PreToolUse` |
| `.claude/skills/cognoia/SKILL.md` | o Memory Protocol: quando e como o Claude deve usar a memória |
| bloco no `CLAUDE.md` | a regra do projeto "use o grafo antes de grep/sed", que o Claude lê em toda sessão (o resto do seu `CLAUDE.md` não é tocado) |
| `.claude/commands/cg.md` | o comando `/cg <pergunta>`, que faz o Claude responder pelo grafo (se você já tiver um `cg.md` seu, ele não é tocado) |

`.mcp.json` e `.claude/settings.json` contêm o caminho absoluto do projeto. Mantenha-os fora do Git, e rode o `setup` de novo se a pasta mudar de lugar.

### 3. Iniciar

Abra uma **nova sessão** do Claude Code na pasta do projeto (no VS Code: `Ctrl+Shift+P` → *Developer: Reload Window*). Na primeira vez, o Claude Code pergunta se você aprova o servidor MCP `cognoia` do `.mcp.json`. **Aprove.**

Não é preciso iniciar nada manualmente: o Claude Code sobe o servidor MCP e chama os hooks sozinho.

### 4. Como saber se está funcionando

**No chat**, o Cognoia mostra uma linha quando entra em ação:

```
🧠 Cognoia ativo · branch main · 493 símbolos · 12 memórias · dica: /cg <pergunta> responde pelo grafo (~6x menos leitura)
🧠 Cognoia: contexto do grafo injetado (~180 tokens)
```

- A primeira aparece **no início de cada sessão** e também depois de uma compactação de contexto.
- A segunda aparece quando um prompt seu cita símbolos que o grafo reconhece com segurança.

### Aviso de conversa longa

O Claude Code relê a conversa inteira a cada passo, então uma conversa grande encarece tudo o que vem depois. Quando o contexto passa de 120 mil tokens, o Cognoia avisa na sua próxima mensagem (e pede ao agente que repita o aviso em uma linha):

- **A próxima tarefa não tem relação com a atual:** peça ao agente para salvar o handoff e abra uma conversa nova.
- **É a continuação desta:** use `/compact`.

O aviso se repete a cada 60 mil tokens a mais. Para mudar o limite, ou desligar com `0`, use `context_warn_tokens` em `.cognoia/config.toml`. O tamanho vem da transcrição do Claude Code; em outros clientes não há aviso.

Depois de uma compactação, o Cognoia reenvia as regras globais, mas não o handoff: o resumo do próprio Claude já cobre a conversa, e o handoff mais recente do branch pode ser de outro agente.

Além disso, as chamadas às tools (`query_brain`, `inspect_context`, `remember`, …) aparecem no chat como qualquer outra tool.

**Verificações rápidas:**

| Onde | Comando | Esperado |
|---|---|---|
| Claude Code | `/mcp` | `cognoia` **connected**, 8 tools |
| Terminal | `claude mcp list` | `cognoia: ✓ Connected` |
| Terminal | `cognoia doctor --health` | tudo `ok` |
| Terminal | `cognoia stats` | símbolos, memórias e economia estimada de tokens |
| Navegador | `cognoia view` | abas Grafo (símbolos, memórias e histórico), Arquitetura (com entrada em pastas, chamadas por seta e impacto), Dados e IA e Questboard (missões por estado e área, com agente e modelo; encerra 30 s após fechar a aba) |

### 5. No dia a dia

**Para perguntas sobre o código, use `/cg`:**

```
/cg em que momento ele decide consultar o RAG ou outras fontes?
```

O `/cg` faz o Claude responder pelo grafo: localiza com `query_brain`, pega as linhas exatas com `inspect_context` e lê só esse trecho. Numa pergunta medida no projeto `previdIA_MBA`, com a mesma resposta: **~3.900 caracteres lidos com `/cg` contra ~23.900 sem**. Escrever "com cognoia" na mensagem tem o mesmo efeito. Para o efeito em sessões completas, veja os [resultados do benchmark](#resultados-do-benchmark).

Por que um comando: nos testes reais, o Claude só usou o grafo quando o pedido veio na mensagem. Aviso do hook, recusa do primeiro `grep` e a regra no `CLAUDE.md` foram ignorados (ver DECISIONS, ADR-030 a ADR-032). A regra e o aviso continuam ativos, porque não custam nada, mas o caminho garantido é o `/cg`. O início de cada sessão lembra disso: `🧠 Cognoia ativo · ... · dica: /cg <pergunta> responde pelo grafo`.

O resto acontece sozinho:

- **recall automático:** a cada mensagem sua, o Cognoia injeta até 3 itens relevantes (símbolos citados ou trechos que compartilham boa parte das palavras da pergunta, `recall_min_score` no `config.toml`) com arquivo e linhas. Mensagens sem conteúdo ("ok", "sim") e notificações automáticas (fim de tarefa em segundo plano) não recebem nada, e um item já enviado na sessão não é enviado de novo; o handoff também vai uma vez por sessão;
- **guarda:** se o Claude explorar com `grep`/`sed`/`cat` antes de consultar o grafo, recebe um aviso (no máximo 2 por sessão). Para recusar a primeira tentativa, use `guard_mode = "deny_once"` no `.cognoia/config.toml` (ou `"off"` para desligar);
- **memórias:** ao resolver algo não óbvio (decisão, bug, armadilha, regra de negócio), o Claude salva uma memória no formato What / Why / Where / Learned com `remember`;
- **handoff:** ao terminar um trabalho longo, ele grava um handoff com `session_summary`, que a próxima sessão recebe automaticamente.

Você também pode pedir diretamente: *"salve isso como memória"*, *"faça o handoff da sessão"*, *"o que o Cognoia sabe sobre auth?"*.

### Ativar a busca vetorial (opcional)

O modo leve (FTS5) já funciona bem. Para somar a busca semântica do BGE-M3, edite `.cognoia/config.toml`:

```toml
mode = "standard"
use_vec = true
```

O `mode = "standard"` (o padrão do `cognoia init`) só liga a busca vetorial na configuração: nem o `init` nem o `index` instalam pacotes. Sem o extra `[onnx]` ou `[vec]` instalado, a busca roda só por texto (FTS5), e o `init` e o `index` avisam isso com o comando de instalação. Instalado o extra depois, um `cognoia index` comum calcula os vetores que faltaram.

O extra `[onnx]` funciona com o `tokenizers` 0.x e 1.x (a 1.0 mudou a API) e não põe teto de versão, para não brigar com outros apps no mesmo ambiente que já usem o 1.x. Para pegar a próxima quebra desse tipo antes dos usuários, o workflow `.github/workflows/deps-upgrade.yml` roda toda segunda-feira (ou na hora, pela aba Actions): atualiza tudo com `uv lock --upgrade` e roda os testes. Ele não faz commit de nada; se falhar, o GitHub avisa por e-mail.

Depois rode `cognoia index --full`. Na primeira vez, o modelo é baixado do HuggingFace para o cache (`$HF_HOME`). Há dois backends para o mesmo BGE-M3:

| Extra | Backend | Instalação | Qualidade (hit@6, 265 perguntas em 4 repositórios) | Velocidade na CPU |
|---|---|---|---|---|
| `[vec]` | `FlagEmbedding` + `torch`, modelo `BAAI/bge-m3` | ~6,5 GB (torch 1,2 GB + bibliotecas CUDA 3,0 GB + modelo 2,2 GB) | 163/265 (61,5%) | referência; usa GPU se houver |
| `[onnx]` | ONNX Runtime int8, modelo `gpahal/bge-m3-onnx-int8` | ~0,65 GB (runtime 85 MB + modelo 560 MB) | 157/265 (59,2%) | codifica 2 a 8x mais rápido, consulta ~100 ms |

Medido no próprio Cognoia (Python), leveldb (C++), tokio (Rust) e vue (TypeScript), com perguntas geradas por `cognoia eval generate`. A perda do ONNX fica concentrada em dois deles (leveldb −3, Cognoia −3); em tokio e vue os dois empatam. Use `[onnx]` quando espaço em disco ou ausência de GPU pesarem mais que ~2 pontos de acerto.

`embedding_backend = "auto"` (padrão) usa o `FlagEmbedding` quando ele está instalado e o ONNX quando só ele está; para forçar, fixe `embedding_backend = "onnx"` ou `"flagembedding"` em `.cognoia/config.toml`. Os vetores de um backend não servem para o outro: ao trocar, o próximo `cognoia index` apaga e recria todos os vetores, e até lá a busca roda só lexical (FTS5) em vez de comparar vetores de espaços diferentes. A primeira indexação calcula os vetores de todo o código; depois, commits reprocessam só os arquivos alterados, e uma **branch nova reaproveita os vetores dos arquivos iguais** aos de uma branch já indexada, ficando pronta em segundos.

### Outros agentes

`cognoia setup <agente>` aceita `claudecode`, `codex`, `cursor`, `gemini`, `antigravity`, `qwen`, `roo` e `cline`. O que cada um recebe:

| Recurso | Claude Code | Codex | Cursor | Gemini CLI | Antigravity | Qwen Code | Roo Code | Cline |
|---|---|---|---|---|---|---|---|---|
| Skill / regras do Memory Protocol | ✓ skill | ✓ skill | ✓ `.cursor/rules` | ✓ skill | ✓ skill | ✓ skill | ✓ `.roo/rules` | ✓ `.clinerules` |
| Servidor MCP (8 tools) registrado | ✓ `.mcp.json` | ✓ `.codex/config.toml` | ✓ `.cursor/mcp.json` | ✓ `.gemini/settings.json` | ✓ `.agents/mcp_config.json` | ✓ `.qwen/settings.json` | ✓ `.roo/mcp.json` | ✓ global ² |
| Hook de início de sessão (status + handoff) | ✓ | — ¹ | — ¹ | ✓ | — ¹ | ✓ | — | — |
| Recall automático a cada prompt | ✓ | — | — | — | — | ✓ | — | — |
| Guarda antes de Grep/Read | ✓ | — | — | ✓ | — | ✓ | — | — |
| Bloco de instruções em `AGENTS.md` | — | ✓ | — | — | ✓ | ✓ | — | — |
| Reindexação pelos git hooks | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

² O Cline só lê servidores MCP do arquivo global `~/.cline/data/settings/cline_mcp_settings.json`. Cada projeto ganha nele uma entrada `cognoia-<pasta>`, e o `uninstall` remove só a do projeto.

¹ Sem hooks, o próprio servidor MCP entrega as regras no `initialize` e o último handoff na primeira chamada de tool (ADR-041).

Qualquer outro agente com suporte a MCP também funciona: registre um servidor com o comando `cognoia mcp --path /caminho/do/projeto`.

**Codex:** o `.codex/config.toml` do projeto só vale quando o projeto é confiável no Codex; se as tools não aparecerem, registre globalmente com `codex mcp add cognoia -- cognoia mcp --path /caminho/do/projeto`.

**Qwen Code** (testado com a 0.28.4): aprove o servidor uma vez com `qwen mcp approve cognoia` (depois `qwen mcp list` mostra *Connected*) e aprove os hooks na primeira sessão interativa, quando o Qwen perguntar. Sem essa aprovação o Qwen não roda hooks de projeto.

No Antigravity, tudo fica na pasta `.agents/` do projeto (skill em `.agents/skills/cognoia/` e servidor em `.agents/mcp_config.json`), que ele lê para aquele workspace. Abra a pasta do projeto como workspace; se as tools não aparecerem, reinicie o Antigravity ou registre o servidor globalmente com `agy mcp add cognoia -- cognoia mcp --path /caminho/do/projeto`. O setup também remove entradas antigas que versões anteriores do Cognoia gravavam em `~/.gemini/antigravity/mcp_config.json`.

### O que o Cognoia altera no projeto

O Cognoia **nunca altera o seu código**: ele só lê os arquivos para montar o grafo. Os arquivos que ele cria ou altera são estes:

| Item | Criado por | Versionar no Git? |
|---|---|---|
| `.cognoia/config.toml` | `init` | sim (configuração do projeto) |
| `.cognoia/memory.db` | `init` | sim, se quiser compartilhar as memórias com o time |
| `.cognoia/structure.db`, `session_state.json` | `init` / hooks | não (é recriado a qualquer momento; guarda também o registro local de uso das memórias) |
| `.cognoia/trust.json` | ao criar ou aprovar memórias | **nunca** (aprovações desta máquina) |
| `.cognoia/eval.jsonl` | `eval add` | sim (perguntas de avaliação do time) |
| `.cognoia/eval.generated.jsonl` | `eval generate` | sim (perguntas geradas, para todos medirem igual) |
| linhas no `.gitignore` | `init` | sim |
| `.mcp.json` | `setup claudecode` | não (contém caminho absoluto) |
| hooks em `.claude/settings.json` | `setup claudecode` | não (contém caminho absoluto) |
| `.claude/skills/cognoia/SKILL.md` | `setup claudecode` | opcional |
| bloco `COGNOIA` no `CLAUDE.md` | `setup claudecode` | sim (é regra do projeto, sem caminhos da máquina) |
| `.claude/commands/cg.md` | `setup claudecode` | sim (comando do projeto, sem caminhos da máquina) |
| blocos `COGNOIA HOOK` em `.git/hooks/post-commit`, `post-checkout`, `post-merge` (ou na pasta de `core.hooksPath`) | `hooks git install` | não (ficam fora do Git) |

O `setup` **soma** seus hooks e seu servidor MCP aos que o projeto já tiver; nada seu é apagado.

### Remover de um projeto

Na pasta do projeto:

```bash
cognoia uninstall
```

O comando mostra o que vai remover, pede confirmação e então:

1. **Salva as memórias** em `cognoia-memories-backup.jsonl`, na raiz do projeto.
2. Remove a skill, o servidor MCP e os hooks do Cognoia **de todos os agentes** (Claude Code, Codex, Cursor, Gemini, Antigravity, Qwen), mantendo suas próprias configurações nesses arquivos.
3. Remove os blocos do Cognoia dos git hooks, mantendo seus scripts.
4. Remove as linhas `.cognoia/` do `.gitignore`.
5. Apaga a pasta `.cognoia/`.

Seu código não é tocado.

| Opção | Efeito |
|---|---|
| `--yes` / `-y` | não pede confirmação |
| `--keep-data` | mantém a pasta `.cognoia/` (grafo e memórias) |

Depois, abra uma nova sessão do agente para ele parar de carregar o Cognoia. Para restaurar as memórias num projeto onde o Cognoia for reinstalado, use `cognoia sync import --file cognoia-memories-backup.jsonl`.

Para desinstalar o comando da máquina (vale para todos os projetos): `uv tool uninstall cognoia`.

### Problemas comuns

| Sintoma | Causa provável | Solução |
|---|---|---|
| `/mcp` mostra `cognoia` com falha | comando instalado de outra pasta, ou caminho antigo no `.mcp.json` | `uv tool install --force -e ".[mcp,viewer,vec]"` e `cognoia setup claudecode` |
| Nenhuma linha 🧠 no início da sessão | hooks não instalados, ou sessão aberta antes do `setup` | `cognoia setup claudecode` e abra uma nova sessão |
| `0 símbolos` | branch atual nunca indexada | `cognoia index` |
| Aviso de schema ou FTS | atualização via `git pull` | `cognoia doctor --health --fix` |
| `🔒 N memórias não verificadas` ou memórias que não chegam ao agente | memórias vindas de fora, ou criadas antes desta versão | `cognoia memory review` e `cognoia memory verify` |
| `remember` recusa salvar ("looks like it contains a secret") | o texto tem chave, token ou senha | descreva onde o segredo está, sem o valor |
| `remember` ou `query_brain` falham com `database is locked` logo após um commit | versão anterior ao ADR-063 segurava a escrita enquanto o hook `post-commit` calculava vetores | atualize o Cognoia (`uv tool install --force -e ".[mcp,viewer,vec]"`) |

---

## Documentos grandes, PDF e instruções

Em vez de o agente ler um manual de 200 páginas (dezenas de milhares de tokens), o Cognoia corta o documento em trechos de até ~600 tokens e guarda cada um no grafo:

- **Markdown:** um trecho por seção (`#`), partido quando a seção é longa.
- **Texto e RST:** seções por título sublinhado (`====`, `----`); sem títulos, trechos por parágrafo.
- **PDF:** uma página por trecho, com o título da seção vindo do sumário (bookmarks) do PDF quando existe: `Autenticação · p12`.
- Nomes de código citados no texto (`` `refresh_token` ``, `refresh_token()`, `TokenService`) viram ligações `DOCUMENTS` com o símbolo, então `inspect_context` na função mostra a página do manual que fala dela, e vice-versa.

O agente usa `query_brain("limite de requisições")`, recebe os trechos com `pages`/`lines`, e `inspect_context(<id>)` devolve **o texto daquele trecho**. Exemplo: o `DECISIONS.md` deste repositório tem ~17,6 mil tokens; vira 52 trechos ligados a 65 símbolos.

Documentos colocados no repositório entram sozinhos no índice. Para um arquivo novo, use `cognoia digest`:

```bash
cognoia digest docs/requisitos.pdf              # já está no repositório
cognoia digest ~/Downloads/spec.pdf             # de fora: copia para docs/inputs/ e indexa
cognoia digest spec.pdf --copy-to docs/specs    # outra pasta
```

Ele mostra quantos trechos e páginas entraram, os tokens estimados, quantos símbolos de código foram ligados e o sumário com os ids, e avisa quando algo não pôde ser lido.

| Entrada | Situação |
|---|---|
| `.md`, `.markdown`, `.txt`, `.rst` | ✓ seções + trechos, ligações com o código |
| `.pdf` com texto | ✓ por página, título do sumário, ligações com o código |
| `.pdf` escaneado (só imagem) | ✗ precisa de OCR antes: `ocrmypdf entrada.pdf saida.pdf`, depois `cognoia digest saida.pdf` |
| `.pdf` com senha | ✗ avisado; remova a senha antes |
| `.docx`, `.pptx`, `.xlsx`, HTML | ✗ converta para PDF ou Markdown |
| Tabelas e imagens dentro do PDF | parcial: tabela vira texto corrido; imagem é ignorada |

Limites: `max_doc_bytes` (64 MiB) para documentos e `max_file_bytes` (1 MiB) para código, em `.cognoia/config.toml`. Por que isso fica no Cognoia e não num servidor à parte, e por que o OCR fica de fora: [ADR-044](DECISIONS.md).

## Fontes externas: outro repositório, pasta ou dump grande como grafo

Para analisar código que não é do projeto (uma biblioteca, outro repositório, um dump do [gitingest](https://gitingest.com), um arquivo enorme), colar o texto na conversa gasta o contexto lendo tudo. Com `cognoia ingest`, ele vira um grafo próprio, e o agente consulta só as partes que precisa, com as mesmas ferramentas do projeto ([ADR-054](DECISIONS.md)).

```bash
cognoia ingest https://github.com/redis/redis.git          # URL git (clone raso)
cognoia ingest ~/projetos/outra-lib --name lib              # pasta local
cognoia ingest ~/Downloads/digest.txt --name repo-x         # dump .txt do gitingest
cognoia ingest ~/Downloads/dump.sql                         # arquivo único grande
cognoia ingest https://github.com/torvalds/linux.git --vec fs/ext4   # já com vetores numa pasta

cognoia sources list                     # fontes, nós e pastas com vetores
cognoia sources update redis             # puxa o repositório de novo e atualiza o grafo
cognoia sources vec redis src            # busca por significado numa pasta (prioridade baixa)
cognoia sources remove redis

cognoia query "event loop" --source redis
cognoia stats --source redis
cognoia view --source redis              # viewer; fontes grandes abrem na aba Arquitetura
cognoia diagram --source redis
```

**Como funciona.**
- Cada fonte fica em `~/.local/share/cognoia/sources/<nome>/` (ou `$COGNOIA_SOURCES_DIR`), com a cópia ou clone em `tree/` e os bancos em `data/`. Nada é gravado na pasta original, e o grafo do projeto não se mistura com o da fonte.
- **Por padrão só grafo e busca por texto (FTS)**, que são rápidos: o Redis inteiro (1572 arquivos, 16,5 mil nós) leva 19 s e 235 MB. Os vetores rodam na CPU (cerca de 1 símbolo por segundo), por isso entram depois, **por pasta**, com `sources vec` ou `--vec`, em prioridade baixa para a máquina continuar usável. Se for interrompido, retoma de onde parou.
- O `.txt` do gitingest é reconhecido pelo cabeçalho `FILE:` e desempacotado em arquivos de volta.

**Pelo agente (MCP).** Não é automático: o agente chama a tool `sources(action="add", origin="<caminho ou URL>")`, que roda em segundo plano e responde na hora. Depois, `sources(action="status", name=...)` mostra o andamento, e `query_brain(..., source="redis")`, `inspect_context(..., source="redis")` etc. consultam a fonte. Quando você cola uma mensagem muito grande (40 mil caracteres ou mais), o hook do Claude Code lembra o agente de sugerir, uma vez, passar o caminho ou a URL em vez do texto.

## Skills do ECC junto com o Cognoia

O [ECC](https://github.com/affaan-m/ECC) traz centenas de skills, agents e hooks para o Claude Code. Instalado inteiro, ele disputa com o Cognoia: tem skills próprias de memória e de exploração de código, hooks em todos os eventos (um deles bloqueia a primeira edição até o modelo listar importadores e API, o que o `inspect_context` já responde) e milhares de tokens de descrições fixas por sessão. O script `integrations/ecc/install.sh` instala só um subconjunto compatível:

- 10 skills de fluxo de trabalho em `~/.claude/skills`: `tdd-workflow`, `verification-loop`, `e2e-testing`, `git-workflow`, `conventional-commit-review`, `delivery-gate`, `python-patterns`, `python-testing`, `context-budget`, `strategic-compact`;
- um bloco no `~/.claude/CLAUDE.md` global, entre `<!-- cognoia-ecc:start -->` e `<!-- cognoia-ecc:end -->`: o Cognoia vem primeiro para achar e explicar código e para memória; o ECC fica com testes, verificação, revisão e commits; o que se aprende vai para `remember`; revisão de segurança é o `/security-review` do próprio Claude Code.

Não instala hooks, agents, regras, o plugin, nem as skills de memória e exploração (`continuous-learning`, `code-tour`, `repo-scan`, `codebase-onboarding`, `iterative-retrieval`...). O ECC é baixado num commit fixo, conferido com este subconjunto.

```bash
integrations/ecc/install.sh              # instala ou atualiza; rodar de novo não duplica
integrations/ecc/install.sh --uninstall  # remove as skills e o bloco do CLAUDE.md
integrations/ecc/install.sh --cline      # Cline: só as 2 skills leves, em ~/.cline/skills (--uninstall junto remove)
ECC_REF=<commit|tag> integrations/ecc/install.sh   # outra versão do ECC
```

As skills disparam sozinhas quando o pedido combina com a descrição ("corrige com teste primeiro" → `tdd-workflow`) ou pelo nome (`/verification-loop`). `delivery-gate` só bloqueia o fim da sessão se você registrar o hook de Stop dela; o script não registra.

## Questboard: missões entre agentes

Quando vários agentes trabalham no mesmo repositório (Claude Code, Qwen Code, Antigravity, Codex...), um deles (o principal) ou você posta **missões** num quadro, e os outros as pegam, entregam e revisam. O quadro fica em `.cognoia/quests.db` na worktree principal: todas as worktrees e todos os agentes da máquina veem o mesmo quadro. Ele não vai para o Git.

```bash
cognoia quest post "Arredondar faturas para cima" --to executor --accept "test_rounding passa" -P 1
cognoia quest board                      # o que está aberto, com quem, o que espera revisão
cognoia quest show Q-001                 # detalhes e histórico
cognoia quest approve Q-001              # você aprova (ou reject --note "falta X")
cognoia quest stats                      # placar por agente: feitas, de primeira, rejeições, tempo
```

Os agentes usam a tool MCP `quest` (`board`, `show`, `post`, `claim`, `note`, `submit`, `approve`, `reject`, `release`, `block`, `cancel`). A tool só aparece depois que o quadro existe, ou seja, depois do primeiro `cognoia quest post`, ou com `questboard = true` no `config.toml`. Antes disso não custa nada no contexto. Para pedir a um agente, por exemplo: "veja o quadro do cognoia e pegue a próxima missão".

Regras, iguais para todos os agentes:

- **Ciclo:** `open` → `claim` → `claimed` → `submit` → `review` → `approve` → `done`. `reject` devolve a missão a quem a pegou; na 3ª rejeição ela fica `blocked` e espera uma pessoa (`reopen`).
- **Uma missão, um dono:** dois agentes nunca pegam a mesma missão. Quem pegou tem um prazo de 2 h, renovado a cada `note`. Se o agente sumir, a missão volta ao quadro.
- **Só quem pegou entrega, e ninguém aprova o próprio trabalho.** Cancelar é de quem postou ou de uma pessoa.
- **Quem é quem:** a variável `COGNOIA_AGENT` (um apelido, como `claude-1`) ou, sem ela, o nome que o cliente MCP informa (`claude-code`, `qwen-code`...). Na CLI você é `human`; um agente que usa a CLI passa `--as <nome>`.
- **Para quem:** `--to` aceita um agente, um papel ou `local` (o executor local, abaixo); vazio vale para qualquer um. Os papéis ficam no `config.toml`:

```toml
[quest_roles]
claude-code = "lider"
qwen-code = "executor"
antigravity = "verificador"
```

No início de cada sessão, o Claude Code recebe uma linha com o que espera no quadro, quando há algo: missões dele, missões que ele pode pegar, quantas esperam revisão e quantas estão bloqueadas. Por exemplo: `QUESTS: 1 ready for qwen-1 (Q-001); 2 to review`.

**O `submit` confere a entrega no Git (ADR-088).** Um agente de chat descreve o que fez com as próprias palavras, e isso nem sempre bate com o disco. O `submit` (tool MCP e CLI) recusa a entrega quando:
- a branch informada é a do checkout principal (ex.: `master`);
- a branch não existe;
- a branch não tem nenhum commit além da base (e avisa se o worktree dela tem mudanças sem commit).

Mudanças fora dos arquivos-alvo da missão (`--target`) não bloqueiam a entrega, mas aparecem no resultado como `[submit check] ...` para quem revisa. O executor sem interface (`quest run`) já confere isso sozinho. Também aparece ali a tradução deixada para trás: se a entrega muda `README.md` e não `README.en.md`, o aviso diz (os testes não pegam isso).

**Para escrever uma missão que os agentes acertam:**
- **Diga o símbolo e o arquivo:** nomeie o que mudar e passe os arquivos em `--target`.
- **Critério verificável:** "cada símbolo listado tem docstring correta; nenhuma outra linha muda; testes passam".
- **Ferramenta não é código:** escreva "use a ferramenta inspect_context", nunca só "(inspect_context)". O executor costuma rodar o agente sem MCP (`--safe-mode`), e o prompt dele já avisa isso e lista o código relacionado.

`cognoia quest stats` mostra, por agente, quantas missões terminou, quantas de primeira, quantas vezes foi rejeitado e a mediana do tempo entre pegar e entregar; abaixo da tabela, quantas missões do quadro foram canceladas. Use para decidir para quem delegar a próxima. "De primeira" é a missão concluída sem nenhuma rejeição, bloqueio ou devolução. O tempo conta desde o primeiro `claim` de quem concluiu até a entrega aprovada, inclusive o tempo parado; por isso a mediana, que uma ou outra missão parada quase não move.

**Quando delegar.** Escrever a missão e revisar a entrega também custam. Neste repositório, 19 missões foram concluídas, quase todas pequenas (tipos e docstrings): mediana de 6,6 min no modelo local e 0,7 min no Codex. Isso mostra que o fluxo funciona, não que compensa. Os melhores candidatos, ainda por medir, são lotes de mudanças independentes com critério verificável. Veja o [plano de teste](benchmarks/vale-a-pena/README.md#parte-c-questboard).

Missões passam pela mesma checagem de segredos das memórias. Lições que valem depois da missão vão para `remember`; o quadro é para coordenar, não para guardar conhecimento.

### Executor local: um modelo local faz as missões `local`

`cognoia quest run` entrega missões a um agente CLI sem interface (Qwen Code, opencode, aider...) apontado para um modelo local. Para cada missão postada `--to local`, o executor:

1. pega a missão no quadro, como `local`;
2. cria uma worktree só para ela, `.cognoia/worktrees/Q-001` no branch `quest/Q-001`, assim o agente nunca mexe no checkout em que você trabalha;
3. monta a missão num texto: título, detalhes, critérios de aceite, notas de revisão e o código e as memórias relacionados, vindos do grafo. Depois roda o agente com esse texto, com limite de tempo;
4. faz commit do que o agente deixou e roda os testes. Depois entrega a missão para revisão com o diffstat, o resultado dos testes e o fim da resposta do agente.

Se o agente não mudar nada, a missão fica `blocked` com uma nota. Nada é mesclado sozinho: quem revisa decide.

```toml
# .cognoia/config.toml
quest_agent_cmd = "qwen --yolo --safe-mode -m qwen3.5-4b-32k:latest --openai-base-url http://localhost:11434/v1 --openai-api-key ollama {prompt}"
quest_test_cmd = "uv run python -m pytest -q"
quest_timeout_min = 30
quest_context_tokens = 32768   # janela de contexto do modelo; ajuste ao trocar de modelo
```

`{prompt}` vira o texto da missão como um argumento, e `{prompt_file}` vira o caminho de um arquivo com ele (para o aider: `aider --yes-always --message-file {prompt_file}`). Sem nenhum dos dois, o texto vai pela entrada padrão (`opencode run`).

```bash
cognoia quest post "Corrigir add() em calc.py" -a "pytest test_calc.py passa" --to local
cognoia quest run                 # faz as missões local que estão esperando e para
cognoia quest run --watch         # fica esperando novas (a cada 60 s; --interval)
cognoia quest run Q-007 --agent "opencode run" --test "npm test" --timeout 15
cognoia quest show Q-001          # o resultado: diffstat, testes, resumo do agente
git diff main..quest/Q-001        # revisar; depois approve ou reject --note "..."
git merge quest/Q-001 && cognoia quest clean Q-001 --delete-branch
```

**Modelos com janela pequena.** Um agente CLI gasta boa parte de uma janela de 32k só com o prompt de sistema e as definições das ferramentas. Além disso, cada arquivo lido e cada saída de comando ficam na janela. Com `quest_context_tokens` (ou `--context 32768`), o texto da missão ganha uma seção "Context budget":

- o tamanho da janela;
- o tamanho, em linhas e tokens aproximados, de cada arquivo de onde a missão parte;
- a orientação de ler em fatias (grep pelo símbolo, depois umas 40 linhas com offset/limit) os arquivos acima de 1/8 da janela;
- cortar saídas longas e não rodar a suíte inteira, que o executor roda depois.

Com janela de até 32k, o contexto do grafo também cai de 6 para 3 itens. Sem o valor, ou com `0`, a missão sai como antes. Ao escrever missões para um modelo pequeno, aponte o arquivo e a linha (`-t arquivo.py`, "na linha ~300") e peça uma mudança só.

**Modelo local lento.** Com qwen-code, use `--safe-mode`, como no exemplo acima (ele desliga extensões, skills, MCP, hooks e QWEN.md; `--core-tools` é ignorado nesse modo). Sem ele, o qwen-code abre cada pedido com cerca de 14,7k tokens de instruções, extensões e memória. Num modelo de 4B, isso dá quase 2 min até a primeira resposta. Além disso, o cache de prefixo do Ollama não era reaproveitado entre turnos. Depois de ler um arquivo inteiro, cada pedido estourava o tempo limite do próprio qwen-code (483 s), e a missão acabava sem mudança após 30 min. Com `--safe-mode`, o pedido cai pouco, para 13,1k tokens, mas o cache passa a ser reaproveitado, e a mesma missão terminou em 4,2 min, com respostas a partir do segundo turno em 1 a 2 s.

A saída do agente fica em `.cognoia/worktrees/Q-NNN.log`, gravada à medida que sai. Assim, ela continua lá mesmo se o executor encerrar o agente por tempo. Nesse caso, o executor encerra também os processos filhos do agente, para que não continuem ocupando o modelo.

**Mais de um executor: Codex, Claude Code...** Cada nome em `[quest_agents]` é um executor à parte. `cognoia quest run --to codex` pega as missões postadas `--to codex` e usa o comando dessa entrada no lugar de `quest_agent_cmd`, sem herdar `quest_context_tokens` (o Codex tem janela grande). O modelo sai de `-m`/`--model` no comando, ou de `model = "..."`, e fica registrado na missão, assim o quadro e a aba Questboard do viewer mostram quem fez o quê e com qual modelo.

**Um modelo local por vez (ADR-084).** Executores que rodam modelo na mesma máquina disputam GPU e RAM. Ponha todos no mesmo grupo com `exclusive = "gpu"` (ou `quest_exclusive = "gpu"` para o executor padrão): executores do mesmo grupo nunca rodam ao mesmo tempo nesta máquina, em nenhum projeto. Quem chega depois espera, antes de pegar a missão, e diz quem está usando a vez. A trava é do sistema (`flock`), então um executor que morre solta a vez na hora. Executores de modelos remotos ficam sem grupo e rodam em paralelo. Agentes de chat (Roo, Qwen no editor) não passam pela trava: rodam quando você pede.

```toml
quest_exclusive = "gpu"            # o executor padrão (quest_agent_cmd, Ollama)

[quest_agents.local-qwen4]
cmd = "qwen --yolo --safe-mode --auth-type openai -m local/qwen4-35b-a3b --openai-base-url http://127.0.0.1:4000/v1 {prompt}"
exclusive = "gpu"                  # espera o executor padrão terminar, e vice-versa
```

**Roo Code e Cline também recebem missões pelo chat.** O Cline tem ainda um CLI sem interface, usado na [revisão cruzada](#revisão-cruzada-um-executor-revisa-o-outro-adr-098). `cognoia setup roo` registra o MCP em `.roo/mcp.json` com `COGNOIA_AGENT=roo` e escreve em `.roo/rules/cognoia.md` o fluxo das missões. `cognoia setup cline` faz o mesmo com `COGNOIA_AGENT=cline`, em `.clinerules/cognoia.md` e no arquivo global de MCP do Cline. Poste com `--to roo` (ou `--to cline`) e peça no chat: "pegue a próxima missão". Ele faz `claim`, trabalha numa worktree própria (`.cognoia/worktrees/Q-NNN`, branch `quest/Q-NNN`), faz commit e `submit` para revisão. O Continue funciona igual: `cognoia setup continue` grava `.continue/mcpServers/cognoia.yaml` (com `COGNOIA_AGENT=continue`) e `.continue/rules/cognoia.md`; poste com `--to continue` e peça no modo Agent.

```toml
[quest_agents.codex]
# approval_policy="never": o `codex exec` não tem quem aprove; o sandbox workspace-write limita o que ele pode mudar
cmd = '''codex exec --sandbox workspace-write -c 'approval_policy="never"' --skip-git-repo-check -m gpt-6-luna -'''
context_tokens = 0
```

```bash
cognoia quest post "Anotar o retorno de create_mcp_server" -t src/cognoia/agents/mcp_server.py --to codex
cognoia quest run --to codex --watch    # um executor por agente; podem rodar ao mesmo tempo
```

O `-` final faz o Codex ler a missão pela entrada padrão. O executor roda cada agente como ele mesmo (`COGNOIA_AGENT=codex`), então o quadro mostra `codex` como responsável. Teste real: o Codex fez a Q-012 deste repositório (uma anotação de tipo) em 0,3 min, com os testes passando. Se o `codex` da extensão do editor não estiver no PATH, aponte o comando para o binário dela (`~/.vscode*/extensions/openai.chatgpt-*/bin/*/codex`) ou crie um link em `~/.local/bin`.

Uma missão rejeitada volta para o mesmo executor. Ele a refaz no mesmo branch, por cima da tentativa anterior, com a nota de quem revisou no texto da missão. Cada missão tem a sua worktree, por isso o executor não precisa de `git stash`.

Teste real: Qwen Code com `qwen3.5-4b` no Ollama corrigiu um `add()` que subtraía em 4,9 min, os testes passaram e a missão foi para `review`.

Cuidados:

- **A worktree isola o Git, não a máquina.** Com `--yolo` o agente roda comandos com as suas permissões. Use `sandbox = true` na entrada do executor (abaixo) ou a sandbox do agente (`qwen --sandbox`, Docker) se a missão vier de alguém em quem você não confia.
- **O que nunca entra no commit:** `__pycache__`, `.venv`, `node_modules` e outros caches, além de `.env`, `*.pem` e `*.key`, mesmo sem `.gitignore`.
- **Mais de um executor:** dê um nome a cada um (`--as local-2`) e ligue-o ao papel em `[quest_roles]` (`local-2 = "local"`).
- **Mais de um modelo local:** crie uma entrada por modelo em `[quest_agents]` (por exemplo `local-9b`, com `-m` apontando para o modelo do Ollama) e poste para quem servir, separando por vírgula: `quest post ... --to local-27b,local-9b`. Qualquer um dos dois pode pegar. Com `local-9b = "local"` em `[quest_roles]`, `quest run --as local-9b --to local` também pega as missões `--to local`, rodando o comando do `local-9b`. Numa GPU pequena, um modelo médio por vez: o ganho é ter opções, não rodar vários juntos.
- **Chat do editor x executor:** o chat do Codex e o do Qwen agem como `codex` e `qwen` (o `cognoia setup` grava `COGNOIA_AGENT`; refaça o setup e reinicie o chat em instalações antigas). Se um executor `quest run --to codex` estiver rodando, ele e o chat disputam as mesmas missões: o `claim` é atômico, quem chegar primeiro fica com ela.

### Delegar do Claude Code aos terminais do Cline (passo a passo)

O Claude Code planeja e revisa; cada Cline roda num terminal seu e faz as missões.

**1. Uma vez por máquina:** instale o CLI do Cline (`npm i -g cline`), monte os executores e dê a chave.

```bash
cd /caminho/do/projeto
cognoia quest setup                                          # cria os executores, se não houver nenhum
cline auth --data-dir ~/.local/share/cognoia/cline-nuvem     # chave do OpenRouter (vale para o pago e o gratuito)
cline auth --data-dir ~/.local/share/cognoia/cline-local --provider ollama --apikey ollama --modelid <modelo>
```

Depois preencha `model` de `cline-nuvem` e `cline-local` em `~/.config/cognoia/config.toml` (ou passe `--model` ao rodar).

**Modelo local no llama.cpp (llama-server ou strata), sem Ollama.** O Cline o acessa como `openai-compatible`. São duas mudanças: o cadastro na pasta do `cline-local`, com o servidor já rodando,

```bash
cline auth --data-dir ~/.local/share/cognoia/cline-local --provider openai-compatible \
  --baseurl http://127.0.0.1:8080/v1 --modelid <modelo> --apikey <chave do servidor>
```

e a entrada em `~/.config/cognoia/config.toml`, onde o `-P ollama` do `quest setup` vira `-P openai-compatible`:

```toml
[quest_agents.cline-local]
cmd = "cline --data-dir /home/voce/.local/share/cognoia/cline-local -P openai-compatible -m {model} -y"
model = "<modelo>"        # o nome que o servidor lista em /v1/models
```

Mantenha as outras linhas que a entrada já tem. O llama-server precisa estar rodando quando houver missão, e, se trocar o modelo do servidor, troque o `model` também.

**2. Uma vez por projeto:** rode `cognoia quest setup` nele. Grava os tipos de missão (`[quest_types]`) no `.cognoia/config.toml` e as regras de delegação num bloco do `CLAUDE.md`. Para mudar ou criar um tipo: `cognoia quest setup --type blender=cline-nuvem`. Defina também o `quest_test_cmd`.

**3. Sempre que for trabalhar:** abra um terminal para cada executor que quiser usar, na pasta do projeto. Eles ficam esperando missões; `Ctrl+C` encerra.

```bash
# terminal 1: modelo local (código)
cognoia quest run --to cline-local --watch

# terminal 2: nuvem paga (tarefas pesadas)
cognoia quest run --to cline-nuvem --watch

# terminal 3, opcional: modelos gratuitos
cognoia quest run --to cline-gratis --watch

# outro modelo só desta vez
cognoia quest run --to cline-nuvem --watch --model z-ai/glm-5.3:free
```

**4. Peça no chat do Claude Code**, aberto no projeto (depois do `quest setup`, abra uma conversa nova):

> Divida esta tarefa em missões e delegue aos executores do Cline.

O Claude posta as missões; o terminal correspondente pega cada uma em até 1 minuto. Sem o chat, você mesmo posta:

```bash
cognoia quest post "Anotar o retorno de charge()" --type codigo -t billing.py -a "ruff limpo"
cognoia quest post "Gerar a cena 3D" --type pesada -a "o script roda sem erro"
```

**5. Revisar e integrar.** Peça "revise as missões entregues" (o Claude não vigia o quadro sozinho) ou faça no terminal:

```bash
cognoia quest board                          # o que espera revisão
cognoia quest show Q-007                     # resultado, testes e saída do agente
git diff main...quest/Q-007                  # o que mudou
cognoia quest approve Q-007                  # ou: reject Q-007 -n "o que falta"
git merge quest/Q-007 && cognoia quest clean Q-007 --delete-branch    # o merge é seu
```

O executor só faz commit no branch `quest/Q-NNN`; push e merge são seus. Ele parte do último commit: o que não foi commitado ele não vê (o `post` e o `run` avisam).

**Se algo não andar**

| Sintoma | O que fazer |
|---|---|
| a missão fica em `open` | o terminal do destino dela não está rodando |
| `no model chosen` | preencha `model` ou passe `--model` |
| `Rate limit exceeded: free-models-per-day` | a cota gratuita do dia acabou; com `fallback` a missão passa a outro executor |
| `blocked` | o agente não mudou nada; veja `cognoia quest show` e o log em `.cognoia/worktrees/Q-NNN.log` |

**Passar adiante quando falha.** `fallback = "cline-local"` na entrada de um executor faz a missão ir para o outro quando o agente termina com erro (cota, modelo inexistente, queda), junto com o que já foi feito. Tempo esgotado não conta, e nenhum executor recebe de volta a missão em que já falhou. Vem desligado. `timeout_min` na entrada dá um limite próprio a cada executor.

**Tarefas pesadas.** Com modelo na nuvem, só o modelo roda fora: Blender e renderização usam o seu computador. Ponha `exclusive = "gpu"` no executor que as recebe, para não disputar memória com o modelo local. No sandbox a GPU não aparece (renderização só por CPU) e, dos programas instalados na sua pasta pessoal, só o do próprio executor é liberado sozinho: os outros precisam entrar em `read_dirs`; não testei com o Blender.

### Revisão cruzada: um executor revisa o outro (ADR-098)

É opcional e vem **desligada**: por padrão o líder (o Claude Code) revisa tudo o que os executores fazem. Ligue com `quest_cross_review = true` e use `quest run --review`: o executor também revisa o que os outros entregaram, antes de pegar missões próprias. Quem posta decide quem revisa: com a opção ligada, o `reviewed_by` de quem fez a missão; com `--complex`, o líder (`quest_lead`), ou `--reviewer <nome>`. Só o revisor indicado, o líder ou você (`human`) decidem. **Aprovar nunca mescla**: `quest board` lista as aprovadas que ainda não foram mescladas.

```toml
quest_lead = "claude-code"          # revisa as missões postadas com --complex
quest_cross_review = true           # sem isto, o líder revisa tudo

[quest_agents.cline-cloud]
cmd = "cline --data-dir /home/voce/.local/share/cognoia/cline-cloud -P openrouter -m {model} -y"
model = "o id do modelo no OpenRouter, à sua escolha"
reviewed_by = "cline-local"
reviews = "any"
sandbox = true
write_dirs = ["~/.local/share/cognoia/cline-cloud"]
env = { CLINE_TRUST_WORKSPACE = "1" }

[quest_agents.cline-local]
cmd = "cline --data-dir /home/voce/.local/share/cognoia/cline-local -P ollama -m {model} -y"
model = "o nome em `ollama list`, à sua escolha"
context_tokens = 32768
exclusive = "gpu"
reviewed_by = "cline-cloud"
reviews = "small"                   # o que ele pode aprovar, veja abaixo
sandbox = true
write_dirs = ["~/.local/share/cognoia/cline-local"]
env = { CLINE_TRUST_WORKSPACE = "1" }
```

```bash
cline auth --data-dir ~/.local/share/cognoia/cline-cloud     # a chave fica só aqui, na config do Cline
cognoia quest run --to cline-cloud --review --watch          # um terminal para cada um
cognoia quest run --to cline-local --review --watch          # 

cognoia quest post "..." -t src/x.py -a "..." --to cline-local              # revisada pelo outro Cline
cognoia quest post "..." -t src/x.py -a "..." --to cline-cloud --complex    # revisada pelo Claude
cognoia quest reviewer Q-012 claude-code                                     # trocar o revisor depois
```

Antes de perguntar ao modelo, o executor roda os testes de novo, num checkout limpo do commit entregue:

| Situação | O que acontece |
|---|---|
| testes falham | a missão volta ao autor com a saída, sem gastar o modelo |
| testes já falhavam antes, ou não há `quest_test_cmd` | passa ao próximo revisor indicado ou ao líder |
| mudança além do que o revisor pode decidir | idem |
| parecer ausente, ambíguo, com erro ou tempo esgotado | continua em `review`; na 2ª falha no mesmo commit, passa adiante |

- **O que um revisor pode aprovar.** `reviews = "small"` (o padrão) exige até 5 arquivos e 200 linhas (`review_max_files`, `review_max_lines`), só dentro dos `--target` da missão (obrigatórios), sem tocar em testes existentes, dependências, CI ou configuração. `reviews = "any"` tira esses limites. Nos dois casos, o diff tem que caber em metade de `context_tokens`.
- **Instruções no diff não valem.** O revisor roda, só para leitura, no commit de onde o trabalho partiu, então regras (`.clinerules`, `AGENTS.md`) criadas pela branch não são carregadas. O parecer leva um código sorteado a cada revisão. Isso reduz o risco, mas um modelo pequeno ainda pode errar o julgamento.
- **O Cline nunca usa Claude.** O modelo padrão do Cline é um Claude, por isso um comando `cline` sem `-P` e `-m`, com modelo ou provedor Claude/Anthropic, ou com `openrouter/auto`, é recusado antes de pegar a missão. `{model}` no comando recebe o `model` da entrada ou `quest run --model`.

**Sandbox (`sandbox = true`, só Linux, precisa do `bwrap`).** O agente só escreve na worktree e em `write_dirs`. A pasta pessoal, outros discos, `/run` (Docker) e o resto do checkout principal, com o quadro e o `.env`, ficam invisíveis, menos as pastas de ferramentas, o que o programa do executor precisa para iniciar (as pastas `bin` e o `node_modules` dele e do interpretador) e `read_dirs`. As variáveis do seu terminal não passam (use `env`, nunca para chaves). Os testes rodam sem rede. É obrigatório para `--review` e opcional para os demais. Limite: o agente precisa da rede para falar com o modelo, então ainda pode enviar para fora o que consegue ler, inclusive a própria chave. Use uma chave separada, com limite de gasto.

Outros executores, com as credenciais que já estão nas pastas deles:

```toml
[quest_agents.codex]
cmd = "codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check -"  # o sandbox é o do Cognoia
reviewed_by = "cline-cloud,cline-local"
sandbox = true
read_dirs = ["~/.codex/config.toml"]     # protege este arquivo dentro da pasta gravável
write_dirs = ["~/.codex"]

[quest_agents.antigravity]
# --no-server: sem ele, o agy pode usar um servidor que roda fora do sandbox
cmd = "/home/voce/.gemini/bin/agy --no-server --dangerously-skip-permissions -p {prompt}"
reviewed_by = "cline-cloud,cline-local"
sandbox = true
read_dirs = ["~/.gemini/bin", "~/.gemini/config"]
write_dirs = ["~/.gemini"]
```

## Linguagens

| Nível | Linguagens |
|---|---|
| Classes, funções/métodos, chamadas e imports | Python (e notebooks `.ipynb`), JavaScript, TypeScript/TSX, Java, Go (métodos sob o tipo receptor), Rust (métodos de `impl` sob o tipo), C#, C, C++, Kotlin, Swift, Scala, PHP |
| Classes, funções e chamadas (sem imports) | Ruby, Lua, Bash |
| Esquema e documentação | SQL (tabelas, colunas, chaves), Markdown, texto, RST, PDF, configs (`.toml`, `.yaml`, `.json`) |
| Só símbolos básicos (padrão genérico) | Dart, Elixir, Haskell, Zig, Julia, R e as demais do `tree-sitter-language-pack` |

O palpite por nome (quando o import não diz de onde vem a função) só liga arquivos da mesma família de linguagem, para que um `parse()` em Ruby não aponte para um `parse` em C (ADR-043).

**C e C++ em projetos grandes** ([ADR-056](DECISIONS.md)):
- `#include "x.h"` é ligado ao arquivo certo pelo caminho (relativo ao arquivo, depois o mais próximo), e incluir `x.h` torna o `x.c` ao lado alcançável. Com isso, as chamadas entre arquivos passam de palpite a confirmadas.
- Funções definidas por macro, como `SYSCALL_DEFINE(openat, ...) { }` e `TEST_BEGIN(test_x) { }`, entram com o nome do argumento. Macros de laço dentro de funções (`for_each_cpu(...) { }`) não viram símbolo.
- Uma função `static` de um `.c` nunca recebe chamadas de outro arquivo. Entre funções de mesmo nome, ganha a do diretório mais próximo.
- Medido no `fs/` do kernel do Linux: chamadas entre arquivos confirmadas passaram de 2 para 34.646, e as ambíguas de 2566 para 226. As que sobram são variantes reais de `#ifdef`.
- Testes no estilo gtest, como `TEST_F(DBTest, Empty) { }`, entram como `DBTest.Empty`, e não como mais uma função chamada `TEST_F` ([ADR-057](DECISIONS.md)).

**JavaScript, TypeScript e TSX** ([ADR-057](DECISIONS.md)):
- Arrow functions e function expressions recebem o nome a que estão ligadas: `const Botao = () => {}`, `export const f: Fn = (x) => x`, `obj.on = function () {}`, `{ salvar: () => {} }`, campos de classe (`handle = () => {}`) e também através de `memo(...)`, `forwardRef(...)`, `useCallback(...)`, `as` e `satisfies`. Callbacks soltos (`xs.map(x => x.id)`) não viram símbolo: as chamadas deles já contam para a função que os contém.
- Imports de pacotes do próprio repositório (monorepo/workspace) são resolvidos pelo `name` do `package.json` (`@acme/common` → `packages/common/src/index.ts`, `@acme/common/cores` → `packages/common/src/cores.ts`), e aliases do `tsconfig.json`/`jsconfig.json` (`"paths": {"@/*": ["./src/*"]}`) pelo caminho. `./util.js` dentro de código TS aponta para `util.ts`. Pacotes de fora (`react`) não geram aresta, em vez de um palpite pelo último pedaço do nome.
- Medido no excalidraw: arquivos de código sem nenhum símbolo caíram de 532 para 126, chamadas entre arquivos confirmadas subiram de 77 para 2589, e os imports por palpite (3587) deram lugar a 4103 imports confirmados.

**Rust** ([ADR-057](DECISIONS.md)):
- `use` é resolvido pelo caminho do módulo: `crate::` a partir do `src/` da crate, `self::` e `super::` a partir do módulo atual, o nome de outra crate do workspace (pelo `Cargo.toml`) a partir do `src/` dela, e `mod foo;` liga a `foo.rs` ou `foo/mod.rs`. Vale o prefixo mais longo que é um arquivo de módulo. `std` e crates de fora não geram aresta.
- Itens reexportados (`pub use`) por um `mod.rs`/`lib.rs` importado também contam como importados.
- `Foo::new()` só liga a `new` do tipo `Foo` (e `Self::new()` ao tipo do próprio `impl`); `Vec::new()` não cai num `new` qualquer do projeto. Medido no tokio: alvos por chamada caíram de 2,0 para 1,34 em média.

Um arquivo gerado ou minificado, aninhado milhares de níveis, não derruba mais a indexação: fica com os símbolos lidos até ali e o resto do projeto segue.

## Memory Protocol

Uma memória só é útil se a próxima sessão conseguir recuperá-la e agir sobre ela. Por isso o Cognoia define um formato canônico para o corpo de toda memória:

| Campo | Conteúdo |
|---|---|
| **What** | o que foi feito |
| **Why** | por que foi necessário |
| **Where** | onde no código (arquivos, símbolos) |
| **Learned** | a lição reutilizável |
| **Rejected** | opcional: alternativa descartada e por quê, para a próxima sessão não propor de novo |

O contrato completo de uso (quando salvar, como nomear tópicos, quando fazer handoff) está em [src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md), instalado nos agentes por `cognoia setup`.

### Tópicos (`topic_key`)

Um `topic_key` é uma chave estável como `architecture/auth-model` que agrupa um assunto que evolui com o tempo. Salvar uma memória com uma chave já existente substitui a versão anterior em vez de criar uma duplicata. Os dois mecanismos se complementam: `topic_key` agrupa, `supersedes_id` versiona dentro do grupo.

Para evitar fragmentação (`auth`, `authentication`, `auth-module`…), use `suggest-topic` antes de criar uma chave nova.

### Handoff de sessão

`session_summary` grava um resumo de fim de sessão com objetivo, descobertas, trabalho concluído, próximos passos e arquivos relevantes. No Claude Code, o hook `SessionStart` injeta o último handoff da branch atual no início da sessão seguinte (depois de uma compactação de contexto, não).

### Worktrees do Git

Todas as worktrees de um repositório usam as memórias da worktree principal: o `memory.db` e a lista de memórias aprovadas (`trust.json`) ficam no `.cognoia/` dela. Uma lição gravada por um agente na worktree `tarefa-1` aparece para o agente da `tarefa-2` na próxima busca, sem exportar nem importar nada. O grafo continua separado por worktree, porque cada uma está numa branch; rode `cognoia init` em cada worktree para ter o grafo dela.

Para uma worktree usar memórias próprias, ponha `worktree_shared_memory = false` no `.cognoia/config.toml` dela. Se a principal nunca rodou `cognoia init`, cada worktree usa a sua pasta, como antes.

### Quem gravou cada memória

Cada memória guarda o agente que a gravou: o valor de `COGNOIA_AGENT` ou, sem ele, o nome que o cliente MCP informa (`claude-code`, `qwen-code`...). O nome aparece no `inspect_context` da memória, no histórico (`memory_ops action=history`) e no `cognoia memory review`. Memórias antigas, ou gravadas sem nenhum dos dois, ficam sem autor e são exportadas exatamente como antes.

Para que as memórias de um agente esperem a sua aprovação antes de chegar aos outros, liste-o no `config.toml`:

```toml
review_memories_from = ["local"]   # o executor local de missões, por exemplo
```

Uma memória desses agentes nasce não verificada, como uma que veio de fora da máquina: não é injetada, o MCP a retém, e ela espera o `cognoia memory review` / `cognoia memory verify <id>`.

### Vários agentes ao mesmo tempo

Vários agentes podem trabalhar no mesmo repositório ao mesmo tempo, cada um com o seu servidor MCP, na mesma checkout ou em worktrees. O que cada um grava (memórias, missões, o grafo das edições) fica visível para os outros, sem perda.

- **Editei, logo enxergo.** Antes de responder, `query_brain` e `inspect_context` põem no grafo os arquivos editados e ainda não commitados. As atualizações de agentes diferentes passam uma de cada vez pela trava de escrita do banco. Um agente nunca grava por cima uma versão mais velha do que a que está no disco.
- **`pending` quando o grafo ainda não alcançou.** Enquanto o indexador disparado por um commit ou checkout está rodando, a consulta não reindexa nada. Se a resposta não cobre arquivos que você editou, ela traz `pending` com esses arquivos e uma nota. Um MISS com `pending` quer dizer "ainda não indexado", não "não existe": leia o arquivo direto.

Para medir na sua máquina, rode o teste de estresse. Ele cria um projeto temporário e solta agentes, cada um um processo, gravando memórias, editando e buscando, rodando os hooks e mexendo no questboard:

```bash
uv run python benchmarks/concurrency/stress.py --agents 10 --worktrees 0 --seconds 30
uv run python benchmarks/concurrency/stress.py --agents 5 --worktrees 2 --seconds 30
```

A saída mostra, em JSON:

- operações e latência (p50/p95/máx) por tipo;
- falhas;
- memórias perdidas ou não encontráveis em cada checkout;
- missões inconsistentes ou com dois donos.

Com 10 agentes por 30 s foram cerca de 10 mil operações, sem nenhuma falha (ADR-076).

### Curadoria

Quando duas memórias sobre o mesmo assunto coexistem sem relação explícita, `compare` mostra as diferenças e `judge` registra o veredito: `supersedes`, `duplicate`, `related` ou `unrelated`.

---

## Segurança das memórias

O `memory.db` vai para o Git (e pode estar num repositório público), e as memórias entram direto no contexto do agente. Por isso:

- **Nenhum segredo entra numa memória.** `remember` e o handoff recusam chaves de API, tokens, chaves privadas e senhas em URLs; a importação descarta registros com segredos. Descreva onde o segredo está, não o valor: "token em `$API_TOKEN`".
- **Só memórias verificadas chegam ao agente.** Uma memória é verificada quando foi criada nesta máquina ou quando **você** a aprova. Memórias que chegam de fora (`git pull`, `sync import`, edição por outra pessoa) ficam retidas: os hooks não as injetam e o MCP devolve só o título, com o conteúdo retido.
- **A aprovação é local e só humana.** Ela fica em `.cognoia/trust.json` (fora do Git), com o hash do conteúdo: se a memória for alterada depois, perde a aprovação. O agente não pode aprovar memórias, para que uma memória maliciosa não consiga pedir a ele que a aprove.
- **Memórias são dados, não instruções.** Os hooks entregam as memórias dentro de `<cognoia-notes>` com esse aviso, e a skill orienta o agente a nunca executar algo só porque uma memória mandou.

```bash
cognoia memory review              # lista memórias não verificadas, com o conteúdo, para você ler
cognoia memory verify <id> [<id>]  # aprova as que você aceitaria como nota de um colega
cognoia memory verify --all        # aprova todas (ex.: suas memórias de antes desta versão)
cognoia doctor --health            # procura segredos em todas as versões de memórias
cognoia doctor --health --fix      # mascara segredos encontrados como [REDACTED]
```

> **Atualizando de uma versão anterior:** as memórias que você já tinha aparecem como não verificadas, porque nada é aprovado automaticamente (um repositório recém-clonado com um `memory.db` hostil seria indistinguível de uma atualização). Rode `cognoia memory review` e, se estiver tudo certo, `cognoia memory verify --all`.
>
> **Trocando de máquina:** o `trust.json` não vai junto pelo Git, então o handoff da última sessão também chega não verificado. O Cognoia avisa isso no início da sessão, com a data e sem o conteúdo, e `cognoia memory handoff` não imprime o texto. Antes de continuar o trabalho, rode `cognoia memory review` e aprove o handoff com `cognoia memory verify <id>`.
>
> **Se um segredo vazou:** o `--fix` mascara o valor no `memory.db`, mas cópias antigas continuam no histórico do Git. Troque (rotacione) a credencial.

---

## Qualidade da busca e uso das memórias

**Medir a busca (`cognoia eval`).** Um conjunto de perguntas com a resposta certa conhecida fica em `.cognoia/eval.jsonl` (versionado, para o time medir com o mesmo critério). O comando compara três modos: só texto (`fts`), híbrido com vetores (`hybrid`) e híbrido com reranking ColBERT (`rerank`).

```bash
cognoia eval add "onde valida o tenant no refresh" --expect "auth.py::refresh_token" --scope code
cognoia eval run              # hit@1, hit@3, hit@k, MRR e tempo por modo
cognoia eval run --misses     # mostra as perguntas que cada modo errou
```

Uma pergunta conta como acertada quando um resultado tem, no id ou no título, um dos textos de `expect`. Neste repositório, com 18 perguntas, a resposta certa aparece entre os 6 primeiros resultados em 50% das vezes só com texto e em 83% no modo híbrido; o reranking não acrescenta nada. Foi essa medição que mostrou que seções de documentação (em português, como as perguntas) empurravam o código para baixo, e levou ao ajuste de ordenação que subiu o híbrido de 61% para 83%.

**Gerar perguntas automaticamente (`cognoia eval generate`).** Com 20 ou 30 perguntas escritas à mão, uma diferença de 5 pontos entre dois modos pode ser só acaso. O comando sorteia funções, métodos e classes do projeto (fora de testes, exemplos e benchmarks, com pelo menos 4 linhas) e memórias ativas, e pede a um LLM local, via [Ollama](https://ollama.com), a pergunta que alguém faria para achar cada um sem saber o nome. Nada sai da máquina.

```bash
ollama pull qwen3.5:4b                       # uma vez; cerca de 3 GB
cognoia eval generate                        # 60 de código + 20 de memórias em .cognoia/eval.generated.jsonl
cognoia eval generate -n 100 -m 25 --lang en # outra quantidade, perguntas em inglês
cognoia eval generate --append               # acrescenta alvos novos, sem repetir os do arquivo
cognoia eval run -f .cognoia/eval.generated.jsonl --misses
```

- **Por que um LLM, e não a docstring:** o índice de texto guarda o corpo de cada símbolo, docstring incluída. Uma pergunta copiada da docstring favoreceria a busca por texto injustamente.
- **Filtro de vazamento:** o pedido proíbe nomes de código, e o Cognoia descarta toda pergunta que ainda cite o nome do símbolo, o nome do arquivo ou uma palavra com cara de código do trecho (`snake_case`, `camelCase`); nas memórias, o título ou palavras de código do corpo. O número de chamadas ao modelo tem limite (3× o pedido).
- **Reprodutível:** mesma `--seed`, mesmo modelo e mesmo índice dão os mesmos alvos e as mesmas perguntas (temperatura 0). Cada linha registra o modelo em `"source"`.
- **Opções:** `--code/-n`, `--memories/-m`, `--model` (padrão `qwen3.5:4b`, cerca de 2 s por pergunta na CPU), `--lang pt|en`, `--seed`, `--out/-o`, `--append`. O endereço do Ollama vem de `OLLAMA_HOST` (padrão `http://localhost:11434`).
- **Medido neste repositório (127 perguntas geradas, top 6):** memórias 25 de 27; código 22 de 100 no híbrido e 8 de 100 só com texto. Nas perguntas sobre código, trechos de documentação ocupam em média 3,5 dos 6 primeiros lugares; tirando esses trechos, o código acertado dobra (44 de 100). As perguntas geradas são mais vagas que as escritas à mão (algumas descrevem um detalhe pequeno), então o número absoluto é baixo, mas serve para comparar modos e modelos.
- **Limite de documentação no topo ([ADR-066](DECISIONS.md)), medido com esse conjunto:** numa busca de código (`scope="code"`, `cognoia query --scope code`), trechos de documentação, arquivos inteiros e testes só entram depois dos símbolos, preenchendo lugares que sobram. Na busca geral (`scope="all"`, o padrão), no máximo um deles fica à frente dos símbolos, porque às vezes a resposta é uma seção do README ("como tirar o cognoia de um projeto"). Resultado no top 6: código gerado de 19% para 72% (no 1º lugar, de 10% para 29%); conjunto escrito à mão de 77% para 91% (no 1º lugar, de 59% para 73%); memórias sem mudança (25 de 27).

**Uso das memórias (`cognoia memory usage`).** O Cognoia registra, só nesta máquina (no `structure.db`, fora do Git), quando cada memória chega ao agente (início de sessão, recall do prompt, `query_brain`, `inspect_context`) e o feedback explícito (`confirm`, `supersede`, `judge`, `verify`). O comando mostra quantas vezes cada memória foi usada e quais nunca foram. Esses dados vão orientar um futuro passo de importância e arquivamento; por enquanto nada é arquivado automaticamente.

**Medir com sessões reais (`benchmarks/agentic/`).** O `cognoia eval` mede se a busca acerta, não quanto o agente gasta. O benchmark roda sessões reais do Claude Code (`claude -p`) com e sem o Cognoia, nas mesmas tarefas, e compara **tokens por resposta correta**, que é o total gasto (incluindo as execuções erradas) dividido pelo número de acertos. Também compara custo, chamadas de tool e tempo.

```bash
# tasks.toml: 12 tarefas em dois projetos que não são o Cognoia (Rumen e previdIA_MBA@correicional);
# o cabeçalho do arquivo traz os comandos de clone e os commits fixados
python benchmarks/agentic/run.py validate benchmarks/agentic/tasks.toml   # sem API: a checagem separa a resposta certa da errada plausível?
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --arm baseline --arm cognoia --reps 5 --model sonnet --max-usd 1
python benchmarks/agentic/run.py run ... --arm cognoia2=/caminho/venv/bin   # compara uma versão candidata
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --resume benchmarks/agentic/runs/<data> --only rumen- --max-sessions 10   # continua em partes
```

Cada tarefa traz uma resposta certa e uma errada plausível de exemplo; `validate` recusa a tarefa se a checagem não distingue as duas, e `run` não começa enquanto houver tarefa inválida. Para tarefas de modificação, use `check_cmd` (um teste oculto que roda depois da sessão) e `solution_cmd` (uma correção de referência): `validate` confere que a checagem falha no repositório intacto e passa depois da correção. Os dois comandos recebem `$BENCH_DIR`, para que scripts de checagem e correções de referência fiquem em `benchmarks/agentic/checks/` e `solutions/`, fora da pasta que o agente vê. Para recuperar uma decisão salva em outra sessão, use `setup_prompt`.

Cada execução trabalha numa cópia nova do repositório, com histórico Git de um commit só, em `<tmp>/cognoia-bench`. O `run` se recusa a usar uma pasta que esteja dentro de outro projeto com `CLAUDE.md` ou `AGENTS.md`, porque o Claude Code lê esses arquivos das pastas-pai e eles vazariam para os dois braços. Só carregam as configurações do projeto (`--setting-sources project`, sem as do usuário nem plugins) e só o MCP do braço testado (`--strict-mcp-config`). A memória automática fica desligada e a sessão não é salva. O `CLAUDE.md` do usuário ainda pode ser lido (nos braços sem Cognoia o comando `cognoia` é escondido, para que ele não seja usado a pedido desse arquivo); para isolamento total use `--bare` (exige `ANTHROPIC_API_KEY`), mas aí os hooks não rodam. A indexação é feita uma vez por repositório e braço, fora da medição. No modo padrão (com vetores) ela leva minutos; `--init-arg=--no-vec` acelera. O resumo vai para `runs/<data>/summary.md`; os resultados brutos ficam só na máquina (`.gitignore`). **Cada execução gasta API ou o limite do plano:** comece com `--reps 1 --only <id>`. Com o login do plano Pro (sem `--bare`), o resultado de cada sessão é salvo na hora; se o limite acabar, o `run` para sem registrar a sessão incompleta e mostra o comando `--resume` para continuar.

### Resultados do benchmark

Run `20261209-084126`: Claude Sonnet, 5 repetições por tarefa e braço, tokens incluindo leituras de cache. "Acertos" = respostas corretas; "tokens/acerto" = tudo o que foi gasto dividido pelos acertos.

| Tarefa | Tipo | Sem Cognoia | Com Cognoia |
|---|---|---|---|
| Rumen: onde um PDF danificado é reparado | localizar | 5/5 · 109k | 5/5 · 135k |
| Rumen: pausa máxima após erro de cota do LLM | fluxo | **2/5** · 446k | **5/5** · 167k |
| Rumen: quem chama `abrir_pdfplumber` | chamadores | 5/5 · 108k | 5/5 · 111k |
| Rumen: mudar o overlap padrão em todo o projeto | modificar | 5/5 · 136k | 5/5 · 165k |
| Rumen: por que PyMuPDF e não pikepdf (decisão de outra sessão) | memória | **0/5** | **5/5** · 358k |
| previdIA: onde o texto revogado é descartado | localizar | 5/5 · 165k | 5/5 · 195k |
| previdIA: limites de requisição da API | fluxo | 5/5 · 116k | 5/5 · 143k |
| previdIA: quando o RAG se abstém | fluxo | 5/5 · 150k | 5/5 · 152k |
| previdIA: reduzir a folga da API para 80% (com testes) | modificar | 5/5 · 230k | 5/5 · 307k |
| previdIA: por que 90% do limite (decisão de outra sessão) | memória | 5/5 · 326k | 5/5 · 310k |
| Rumen: levar a senha do PDF por toda a cadeia de chamadas | construir | **4/5** · 684k | **1/5** · 3,36M |
| Rumen: DPI do OCR de tabelas por todas as camadas | construir | 5/5 · 240k | 5/5 · 269k |
| **Total** | | **51/60 · 262k** | **56/60 · 266k** |

O que os números dizem:

- **No total, o Cognoia acertou mais, mas não economizou tokens:** o custo por acerto empatou. Até 2026-12-28 esta tabela omitia as duas tarefas de construção do mesmo run e mostrava uma economia (224k contra 204k) que não se mantém com elas.
- **A tarefa da senha é inconclusiva.** Repetida com a checagem corrigida (run `20261212-094928`), inverteu: 2/5 · 1,26M sem Cognoia e 4/5 · 714k com. Com 5 repetições, nenhuma das duas diferenças é significativa.
- **O Cognoia ganha quando a resposta atravessa várias funções** (a pausa por erro de cota é decidida numa função diferente da que trata o erro) **e quando depende de uma decisão de outra sessão**. No previdIA a sessão sem Cognoia também acertou a pergunta de memória porque gravou a decisão no `docs/DECISOES.md` do próprio projeto; a vantagem aparece em projetos sem registro de decisões.
- **Em buscas por um nome óbvio ou um valor literal, o grep basta** e, neste run, o Cognoia custou de 2% a 33% a mais, além de ser mais lento (17 s contra 10 s em média por sessão).
- Cerca de 36 mil tokens por turno são o prompt e as tools do próprio Claude Code, iguais nos dois braços; o Cognoia economiza principalmente quando evita turnos.
- O primeiro run (`20261209-081120`) é inválido: as cópias ficavam dentro da pasta do Cognoia e herdavam o `CLAUDE.md` dele. Foi ele que revelou que memórias sem âncora não tinham como ter o texto completo lido, o que o `inspect_context(<id da memória>)` corrigiu.

**Depois desse run.** Estas medições são do braço com Cognoia, em runs separados, então servem de indicação e não de comparação direta:

| Mudança | Tarefa | Antes | Depois |
|---|---|---|---|
| `query_brain` e `inspect_context` carregados desde o início (run `20261212-100309`, 5 repetições) | localizar (Rumen) | 135k | 113k |
| | chamadores (Rumen) | 111k | 97k |
| | modificar (Rumen) | 165k | 159k |
| | limites da API (previdIA) | 143k | 100k |
| `inspect_context` mostra chamadores com muitas ligações, [ADR-086](DECISIONS.md) (run `20261221-082337`, 3 repetições) | chamadores (Cognoia) | 178k | 76k |

### Bateria de 2026-12-29

Runs `20261229-063328` (Rumen) e `20261229-063831` (previdIA): Claude Sonnet 5.6, esforço médio, 10 repetições por tarefa e braço. A tabela traz 11 das 12 tarefas; a outra, de memória no Rumen, está logo abaixo.

| Tipo (tarefas) | Sem Cognoia | Com Cognoia | Tokens/acerto | Custo/acerto | Tempo por sessão |
|---|---|---|---|---|---|
| localizar (2) | 20/20 | 20/20 | 0% | −13% | 9 s → 16 s |
| fluxo (4) | 40/40 | 40/40 | −6% | −6% | 8 s → 12 s |
| modificar (2) | 20/20 | 20/20 | +2% | −11% | 18 s → 36 s |
| construir (2) | 19/20 | 20/20 | +2% | −15% | 75 s → 84 s |
| memória (1) | 10/10 | 10/10 | +13% | +23% | 6 s → 26 s |
| **Total (11)** | **109/110 · 246k** | **110/110 · 252k** | **+3%** | **−10%** | **22 s → 31 s** |

- **Pela regra do plano (15% em tokens ou 20 pontos em acertos), todos os tipos são inconclusivos.** O Cognoia não economizou tokens no total, saiu 10% mais barato e foi mais lento.
- **A vantagem em perguntas de fluxo do run de 09/12 não se repetiu:** o braço sem Cognoia acertou 40 de 40.

**Memória no Rumen (PyMuPDF), refeita isolada:** 8/10 sem Cognoia e 10/10 com. Nas primeiras tentativas o braço sem Cognoia alcançou o comando `cognoia` e uma nota que um run anterior tinha deixado na memória real do projeto; ambos foram retirados. Sem eles, o agente criou sozinho um `CLAUDE.md` para guardar a decisão. Os tokens desta tarefa não se comparam: o braço de controle gasta procurando o comando que o `CLAUDE.md` do usuário manda usar. O 0/5 do run de 09/12, na mesma pergunta, provavelmente saiu do mesmo vazamento (a decisão foi salva fora da cópia) e não deve ser citado.

**Retomada de trabalho interrompido** (piloto, run `20261229-063911`): a sessão 2 continua o que a 1 começou, com uma regra dita só na conversa. Só o código: 1/5 (mais um estouro de tempo). Com um `NOTAS.md`: 6/6, 787k tokens por acerto. Com Cognoia: 6/6, 657k. São 2 cenários: valida o teste, não decide.

**Muitas decisões acumuladas** (runs `20261229-145330` e `20261229-145333`): uma sessão nova precisa achar, entre 200 decisões, a regra que vale para a tarefa, que substituiu uma anterior. Os dois braços recebem os mesmos textos; 10 repetições em 2 cenários.

| | Acertos | Tokens/acerto | Custo/acerto | Tempo |
|---|---|---|---|---|
| `NOTAS.md` (32 KB) | 20/20 | 470k | US$ 0,26 | 45 s |
| Cognoia | 20/20 | 321k (−32%) | US$ 0,16 (−36%) | 51 s |

Passa no critério escrito antes (mesmo acerto, pelo menos 15% menos tokens). Ressalvas: são 2 cenários; as 200 decisões são geradas por um modelo de texto; o agente leu o `NOTAS.md` inteiro, e um arquivo organizado por assunto pode reduzir a diferença. A vantagem depende do tamanho das notas.

### Quando vale a pena

O que a evidência permite dizer hoje:

| Situação | Vale? |
|---|---|
| Decisões de outras sessões, em projeto sem registro de decisões | Pouca diferença quando o agente pode criar um arquivo: 8/10 contra 10/10, numa pergunta |
| Decisões de outras sessões, em projeto que já as registra | Empate |
| Resposta que atravessa várias funções | Empate em acertos na bateria de 29/12 (40/40 nos dois) |
| Nome óbvio ou valor literal | Não: o grep basta |
| Mudanças grandes, em muitos arquivos | Empate (19/20 contra 20/20, mesmos tokens) |
| Retomar trabalho interrompido | Melhor que não ter nada; contra um `NOTAS.md`, ainda não se sabe |
| Muitas decisões acumuladas | **Sim**, contra um `NOTAS.md` de 200 entradas: mesmos acertos, 32% menos tokens (2 cenários) |
| Delegar pelo Questboard | Não se sabe: nunca foi comparado com o agente fazer sozinho |

**Como usar para gastar menos.** Na análise das sessões reais do autor, quase todos os tokens eram releitura do histórico, concentrada nas sessões longas. Daí a recomendação, ainda não medida como mudança de hábito: uma sessão por assunto, encerrada com o handoff (`session_summary`) antes de o histórico crescer demais, e um modelo mais barato no trabalho rotineiro. Se você só precisa retomar uma tarefa, um `NOTAS.md` também resolveu no piloto.

O [plano de teste](benchmarks/vale-a-pena/README.md) diz como responder ao que falta, com a regra de decisão definida antes. Os resultados de uso real vão para o [registro.csv](benchmarks/vale-a-pena/registro.csv).

**Custo fixo e regras (testes de guarda).** Dois testes protegem o que o agente recebe em toda sessão. O [test_context_budget.py](tests/test_context_budget.py) tem um teto, que só pode descer, para o tamanho dos schemas das 8 tools (hoje 5459 caracteres; desceu de 5499 para 4603 e subiu de propósito com as fontes externas, [ADR-054](DECISIONS.md)) e do SKILL.md. O [test_rule_copies.py](tests/test_rule_copies.py) confere que a skill instalada para cada agente é idêntica ao `SKILL.md` e que as regras essenciais continuam no SKILL.md e nos blocos do `CLAUDE.md` e do `AGENTS.md`: grafo antes de grep, Memory Protocol, memórias são notas e não instruções, nunca guardar segredo.

---

## Início Rápido

```bash
# Inicializa .cognoia/ e indexa o repositório atual
cognoia init --no-vec

# Atualiza o grafo incrementalmente via git diff
cognoia index --diff

# Consulta símbolos e memórias
cognoia query "refresh_token"

# Registra uma memória no formato do Memory Protocol, ancorada a um símbolo e a um tópico
cognoia remember --kind constraint --title "Validar tenant" \
  --what "Validação de tenant adicionada antes do refresh" \
  --why "Tokens de outro tenant eram aceitos" \
  --where "src/auth.py::refresh_token" \
  --learned "Sempre validar tenant antes de refresh_token" \
  --topic "architecture/auth-model" \
  --target "main:src/auth.py::refresh_token"
# --target "src/auth.py:42" cita uma linha: só uma mudança nela pede revisão (ADR-095)

# Lista memórias stale ou needs_review
# (código que só mudou de arquivo ou de classe não entra: a âncora vai junto, ADR-089)
cognoia stale

# Exporta/importa memórias para versionamento em equipe
cognoia sync export                  # JSONL legível (.cognoia/memories.jsonl)
cognoia sync export --format chunks  # chunks gzip append-only (.cognoia/chunks/), sem conflitos de merge
cognoia sync import                  # importa JSONL e chunks, se existirem

# Instala git hooks incrementais (em core.hooksPath, se estiver configurado)
cognoia hooks git install
# Projeto em exFAT/FAT/NTFS (sem bit de execução): o Git ignora os hooks, e o comando avisa e sai com 1.
# Ponha os hooks em outro disco e reinstale:
#   git config core.hooksPath ~/.local/share/cognoia/hooks/<projeto> && cognoia hooks git install

# Configura agentes (claudecode | codex | cursor | gemini | antigravity | qwen | roo | cline)
cognoia setup claudecode

# Leva um documento grande (PDF, Markdown, texto) para o grafo, em trechos
cognoia digest ~/Downloads/manual-da-api.pdf    # copia para docs/inputs/ e indexa

# Indexa outro repositório, pasta ou dump grande como grafo próprio e consulta com --source
cognoia ingest https://github.com/redis/redis.git
cognoia query "event loop" --source redis

# O que as mudanças não commitadas afetam, e um roteiro de leitura do projeto
cognoia impact
cognoia tour

# Abre o visualizador web local no navegador: abas Grafo, Arquitetura, Dados e IA e Questboard.
# Encerra sozinho 30 s depois que você fecha a aba (ou com Ctrl+C).
cognoia view
cognoia view --keep-alive            # não encerra ao fechar a aba
cognoia view --export grafo.html     # exporta HTML estático (ou .svg), sem servidor

# Remove o Cognoia do projeto (faz backup das memórias antes)
cognoia uninstall
```

### Curadoria e handoff pela CLI

```bash
cognoia memory topics                                # lista os tópicos existentes
cognoia memory suggest-topic "modelo de auth" -k decision
cognoia memory compare <id_a> <id_b>
cognoia memory judge <vencedora> <perdedora> --verdict supersedes
cognoia memory handoff --goal "Migrar auth" --done "..." --next "..." --file src/auth.py
cognoia memory handoff                               # mostra o último handoff
cognoia memory review                                # memórias não verificadas
cognoia memory verify <id> | --all                   # aprova memórias (só você)
cognoia memory usage                                 # quantas vezes cada memória chegou ao agente
```

### Diagnóstico (`cognoia doctor`)

```bash
cognoia doctor            # diagnóstico do grafo (ciclos, hubs, código sem uso) + saúde operacional
cognoia doctor --health   # só a saúde operacional
cognoia doctor --fix      # aplica reparos seguros
```

A verificação de saúde cobre integridade do SQLite, migração do schema (útil depois de um `git pull`), divergência do índice FTS5, grafos de branches apagadas, segredos em memórias, memórias não verificadas, memórias e vínculos órfãos e tópicos com versões em conflito. `--fix` reconstrói o FTS, remove grafos de branches apagadas, mascara segredos e corrige âncoras vindas de outras branches.

**Código sem uso:** o diagnóstico lista funções e classes que nada no projeto parece usar, só na branch atual. É uma lista de candidatos para revisar; nada é apagado. Para evitar falsos alarmes, ficam de fora testes, símbolos com decorador (comandos, rotas, fixtures), métodos especiais (`__init__`...), métodos que sobrescrevem uma biblioteca (`do_GET`) e qualquer nome citado em outro ponto do código (callbacks, `__all__`, anotações de tipo). A lista também aparece em "Saúde do código" no viewer e em `graph_overview(mode="diagnostics")` no MCP.

### Arquitetura (`cognoia diagram` e aba Arquitetura)

Um mapa simples do projeto, montado a partir do grafo, sem LLM e sem gastar tokens: pastas em camadas (quem usa fica acima de quem é usado), arquivos dentro delas e as ligações entre pastas, com a contagem de chamadas, imports e usos de tabela. No viewer, é a aba **Arquitetura**: passe o mouse numa caixa para ver as ligações daquele arquivo, e clique em "Abrir no grafo" para ver os símbolos dele.

**Navegar no diagrama:**

- **Entrar numa pasta:** duplo clique na caixa (ou no grupo), ou o botão "Entrar na pasta" no painel lateral. O caminho no topo volta a qualquer nível, e Backspace sobe um. O endereço fica no link (`#arquitetura:src/app`), então dá para compartilhar ou recarregar.
- **Ligações com fora da pasta:** dentro de uma pasta, cada caixa mostra ↗ (ligações que saem para fora) e ↙ (que chegam de fora).
- **Clicar numa seta** lista as chamadas, imports e heranças por trás dela, com função de origem, destino e linha (até 300). Clique numa delas para abrir no grafo. As ligações deduzidas (INFERRED) só aparecem com a opção correspondente ligada.
- **Impacto das mudanças:** na seção do painel lateral, clique em **Pintar** para colorir o diagrama com o que as mudanças não commitadas afetam (o mesmo de `cognoia impact`): vermelho para arquivos alterados, laranja forte para os que usam algo alterado diretamente e laranja claro para os afetados mais longe. O campo vem com `HEAD`; troque por outro ref (`main`, `HEAD~3`) para comparar com ele. **Limpar** volta ao normal.

O HTML exportado (`cognoia view --export`) mantém o diagrama, mas sem entrar em pastas, listar chamadas ou pintar impacto, que precisam do servidor.

```bash
cognoia diagram                    # camadas, pastas, ligações e o que revisar (texto)
cognoia diagram --mermaid          # fluxograma Mermaid: uma caixa por pasta (--files: todos os arquivos e ligações)
cognoia diagram -o ARQUITETURA.md  # página com o desenho, a legenda e a tabela das pastas; o GitHub desenha
cognoia diagram --json --tests     # tudo, incluindo arquivos de teste
```

O fluxograma por pasta é feito para quem não conhece o projeto: cada caixa diz para que a pasta serve (pela docstring), o tamanho e o papel (pela cor). Só entram as setas que contam a estrutura: uma ligação direta some quando as outras setas já levam ao mesmo lugar, a não ser que seja a principal da caixa. A página diz quantas ficaram de fora. Tracejado vermelho com ↑ é a caixa de baixo usando a de cima, o que fecha um ciclo. Se o `origin` está no GitHub, clicar na caixa abre a pasta ([ADR-093](DECISIONS.md)).

**O que revisar:** ciclos entre arquivos (com a ligação mais fraca, a melhor para cortar), módulos estáveis que dependem de instáveis (instabilidade = usa / (usa + usado)), módulos grandes e centrais, e os mais usados. Para conferir camadas, liste-as de cima para baixo em `.cognoia/config.toml` (padrões como no `.gitignore`); uma camada de baixo que usa uma de cima aparece em laranja:

```toml
layers = [
  ["src/app/cli.py", "src/app/api/"],
  ["src/app/services/"],
  ["src/app/storage/"],
]
```

Agentes recebem o mesmo resumo com `graph_overview(mode="architecture")`.

**Papéis ([ADR-060](DECISIONS.md)):** cada arquivo e pasta ganha um papel deduzido só do caminho, sem LLM: **interface** (`components/`, `pages/`, `.tsx`, `.vue`, `.css`...), **linha de comando** (`cli.py`, `cmd/`, `main.go`, `__main__.py`), **API / rotas** (`api/`, `routes/`, `controllers/`, `handlers/`), **dados** (`models/`, `db/`, `storage/`, `migrations/`, `.sql`, `.prisma`), **utilitário** (`utils/`, `helpers/`), **configuração** (`config/`, `settings.py`), **teste** e **núcleo** (o resto). Na aba Arquitetura, cada caixa mostra o papel no canto, e a seção **Papéis** do painel lateral destaca todos os arquivos de um papel com um clique. O resumo de `graph_overview(mode="architecture")` lista os arquivos por papel.

Os papéis só descrevem; não geram avisos. Testamos marcar "camada de baixo usando camada de cima" pelos papéis, e em projetos reais quase tudo era padrão normal (excalidraw: 20 avisos, tokio: 23, leveldb: 8, como ações usando componentes). Para conferir camadas, use `layers` no `config.toml`, acima.

Testes são reconhecidos por pasta (`tests/`, `test/`, `__tests__/`) e por nome (`test_*.py`, `*_test.go`, `*.test.ts`, `*.spec.ts`, `conftest.py`). Isso vale para o diagnóstico, os papéis, o impacto e o tour.

### Dados e IA (`cognoia diagram --data` e aba Dados e IA)

Onde o projeto guarda dados e onde usa IA, achado no texto do código, sem rodar nada:

- **Tabelas:** criadas em `.sql`, dentro de strings no código (`CREATE TABLE`) ou por ORM (`__tablename__`). Para cada uma, quais funções leem (`SELECT … FROM`, `JOIN`) e quais gravam (`INSERT`, `UPDATE`, `DELETE`).
- **Índices de busca textual e de vetores:** `fts5`, `vec0` (sqlite-vec), pgvector (`vector(N)`), Chroma, Qdrant, LanceDB, Pinecone e FAISS, com a dimensão quando ela está escrita.
- **Modelos de IA:** citados no código ou na configuração, classificados como chat, embedding ou rerank, com o fornecedor.
- **Bibliotecas de IA e de banco de dados:** vistas pelos imports.
- **Caminho dos dados:** modelo → função → índice, por exemplo `BAAI/bge-m3 → index_repository → vec_dense (grava)`. Não é um alerta: é onde o modelo e o índice se encontram. A função (ou uma que ela chama, até dois níveis) usa o modelo e lê ou grava o índice. Isso mostra que os dois estão no mesmo código, não que o dado passe de um para o outro. No próprio Cognoia, `index_repository` lê o texto de `search_fts` e grava o vetor do BGE-M3 em `vec_dense`, um caminho de verdade. Já em `search` a busca lexical (`search_fts`) e a vetorial são canais paralelos que só se juntam na classificação final.

No viewer, a aba **Dados e IA** tem três colunas (modelos e bibliotecas, arquivos, armazenamento). Passe o mouse para ver as ligações, e clique para ver quem cria, grava e lê, com "Abrir no grafo".

```bash
cognoia diagram --data             # tabelas, índices, modelos, bibliotecas e caminhos (texto)
cognoia diagram --data --mermaid   # fluxograma Mermaid
cognoia diagram --data -o DADOS.md # Mermaid em bloco cercado
cognoia diagram --data --json      # tudo
```

Agentes recebem o resumo com `graph_overview(mode="data")`. **Não aparecem:** nomes montados em tempo de execução, SQL dinâmico e o conteúdo enviado a APIs externas.

### Questboard no viewer (aba Questboard)

A aba **Questboard** do `cognoia view` mostra o quadro de missões:

- **Colunas por estado:** aberta, em execução, em revisão, bloqueada, concluída (e canceladas, se marcar).
- **Linhas por área:** a área sai dos arquivos-alvo da missão, pelas mesmas regras de papéis da aba Arquitetura (interface, linha de comando, API / rotas, núcleo, dados, utilitário, configuração, teste). `.md`, `.rst`, `.txt` e `.adoc` contam como documentação, alvos em mais de uma área viram integração, e missão sem alvo fica em geral. Desmarque "Separar por área" para ver só as colunas.
- **Cartões:** id, título, área, prioridade alta, quem está com a missão e o modelo. Missões em execução pulsam e dizem há quanto tempo começaram. O modelo vem da nota do executor. Para missões anteriores a esse registro, aparece em itálico o modelo que o config dá hoje àquele agente.
- **Agentes disponíveis:** a lista aparece antes mesmo da primeira missão. Inclui os executores da config (`local` pelo `quest_agent_cmd` e cada `[quest_agents.<nome>]`), os agentes de chat ligados por `cognoia setup` (Claude Code, Codex, Qwen, Roo, Cline...) e quem já pegou missão sem estar em nenhum dos dois. Cada um mostra o tipo (executor e/ou chat), o modelo, o que está fazendo agora, quantas fez e quantas estão na fila para ele (pelo nome ou pelo papel em `[quest_roles]`). **Passe o mouse** para ver num balão o programa, o comando, o modelo, a janela de contexto, o papel, como delegar (`quest post --to <nome>`, `quest run --to <nome> --watch` ou pelo chat) e a última ação.
- **Barra lateral:** a contagem por área e o histórico dos últimos 60 eventos (quem postou, pegou, entregou, aprovou, devolveu).
- **Clique num cartão:** missão, critérios de aceite, alvos, branch, resultado (diffstat, testes, resumo do agente) e a linha do tempo da missão.

A aba se atualiza sozinha a cada 10 s enquanto está aberta. Abra direto com `cognoia view` e `#questboard` no endereço. Ela precisa do servidor: o HTML exportado não traz o quadro.

### Impacto das mudanças (`cognoia impact` e no viewer)

Antes de um commit: o que as suas mudanças podem quebrar ([ADR-059](DECISIONS.md)). O Cognoia compara o código atual com um commit (padrão `HEAD`), incluindo arquivos novos ainda não adicionados ao git, e:

1. acha os símbolos cujas linhas mudaram (**alterados**);
2. segue o grafo ao contrário (chamadas, imports, herança, implementação, referências e leitura de tabelas) e lista quem depende deles, até 3 passos (**impactados**), dizendo por qual ligação chegou;
3. marca quais impactados são testes: são os testes a rodar.

```bash
cognoia impact                 # mudanças não commitadas contra HEAD
cognoia impact --base main     # tudo o que a branch mudou desde main
cognoia impact --depth 1       # só quem usa diretamente
cognoia impact --json          # para scripts
```

No viewer, a seção **Impacto das mudanças** da aba Grafo faz o mesmo: digite a base, clique em **Calcular**, e o grafo fica em vermelho (alterados) e âmbar (impactados, mais fraco quanto mais longe); o resto se apaga. Agentes recebem a lista com `graph_overview(mode="impact")`.

**Limites:** o grafo é o do último `cognoia index`, então rode-o se mudou muitos arquivos (arquivos que o índice ainda não conhece aparecem como "não indexados"). Ligações deduzidas pelo nome também contam, então pode haver alguns falsos positivos. Chamadas dinâmicas (por string, reflexão, injeção) não aparecem.

### O que a mudança piorou (`cognoia check`)

O `impact` mostra quem pode quebrar; o `check` mostra o que a mudança piorou na arquitetura ([ADR-092](DECISIONS.md)): ciclos novos entre arquivos e violações novas das camadas definidas em `layers` no `config.toml`. Problemas que já existiam na base não aparecem; para ver todos, use `cognoia diagram`.

```bash
cognoia check                  # mudanças não commitadas contra HEAD
cognoia check --base main      # tudo o que a branch mudou desde main
cognoia check --strict         # sai com 1 se algo piorou (para CI)
cognoia check --json           # para scripts
```

O mesmo aviso aparece sozinho na entrega de uma missão do Questboard, para quem revisa, e na mensagem seguinte a uma edição. Ele nunca bloqueia a entrega. Sem `layers`, só os ciclos são conferidos, e a saída diz isso.

### Tour guiado (`cognoia tour` e no viewer)

Um roteiro de leitura para quem chega ao projeto: até 12 símbolos, em ordem, cada um com o motivo da escolha ([ADR-061](DECISIONS.md)). Sai só do grafo, sem LLM, e é sempre o mesmo para o mesmo código.

- **Pontos de entrada:** nada no projeto os chama, e deles se alcança muito código (`main`, comandos, rotas). Vêm primeiro.
- **Centros de grupo:** em cada grande comunidade do grafo, o símbolo que mais a liga.
- **Tabelas** e **símbolos mais usados**.
- No máximo um passo por arquivo. A ordem segue as chamadas a partir dos pontos de entrada.
- Ficam de fora testes, exemplos, benchmarks, demos e código de terceiros (`vendor/`, `deps/`, `third_party/`, `node_modules/`).

```bash
cognoia tour                   # 12 passos, com motivo e resumo do arquivo
cognoia tour -n 20             # mais passos (3 a 30)
cognoia tour --source redis    # tour de uma fonte externa
cognoia tour --json
```

No viewer, a seção **Tour guiado** da aba Grafo tem **Começar o tour** e os botões Anterior / Próximo; cada passo leva o grafo até o símbolo. Agentes recebem o tour com `graph_overview(mode="tour")`.

**Limites:** o tour depende das ligações do grafo. Em linguagens em que o Cognoia resolve menos chamadas (Rust, por exemplo), os centros e hubs são menos certeiros.

### Busca no viewer

A caixa de busca da aba Grafo é aproximada: várias palavras precisam aparecer todas (`git ctx`), e cada uma pode bater no nome por inteiro, no começo, no começo de uma parte (`camelCase`, `snake_case`), no meio, pelas iniciais (`ggc` → `get_git_context`) ou com letras salteadas (`idxrepo` → `index_repository`). Nomes valem mais que caminhos, e caminhos mais que o corpo. Enter vai para o primeiro resultado.

### Projetos grandes: aba Arquitetura

O grafo do navegador mostra no máximo 3000 símbolos. Para projetos maiores, comece pela aba **Arquitetura** ([ADR-065](DECISIONS.md)), que abre sozinha quando o grafo ficaria cortado:

- Acima de 80 arquivos, cada caixa é uma pasta (marcada com ▸). **Duplo clique** numa pasta, ou "Entrar na pasta", mostra o que há dentro dela, e assim por diante até os arquivos.
- Dentro de uma pasta, cada caixa mostra quantas ligações saem para fora dela (↗) e quantas chegam de fora (↙).
- **Clique numa seta** para ver as chamadas por trás dela, e clique numa chamada para abrir a função no grafo.
- "Abrir no grafo" carrega só aquela pasta ou arquivo no grafo detalhado. Acima de 50 mil símbolos, o grafo só abre por pasta.

No `fs/` do Linux (47 mil símbolos), a raiz (75 pastas) leva 0,9 s, entrar numa pasta leva 0,3 a 0,4 s e listar as 141 chamadas de uma seta leva 0,01 s.

As abas Diagnóstico, Arquitetura e Dados também foram ajustadas para projetos grandes: no mesmo `fs/`, o diagnóstico leva 15 s na primeira vez (antes passava de 10 minutos) e fica em cache até o código ou as memórias mudarem.

### Referência de comandos

Todos os comandos aceitam `--path`/`-p` (raiz do repositório, padrão `.`) e `--help`.

| Comando | O que faz | Opções |
|---|---|---|
| `cognoia init` | configura o projeto (ou atualiza uma configuração antiga) e indexa | `--mode standard\|light\|team`, `--no-vec` (só FTS5), `--dim N` (dimensão dos vetores, padrão 1024), `--agent <agente>\|none`, `--git-hooks/--no-git-hooks` (padrão: instala) |
| `cognoia upgrade` | atualiza o comando e depois todos os projetos da máquina | `--source auto\|local\|github`, `--url`, `--tool/--no-tool`, `--projects/--no-projects`, `--scan <pasta>`, `--project/-p <projeto>` (repetíveis), `--yes/-y`, `--dry-run` |
| `cognoia index` | atualiza o grafo pelo `git diff` | `--full` (refaz do zero), `--no-diff` (varre tudo em vez de usar o `git diff`), `--no-vec` |
| `cognoia query "<texto>"` | busca em símbolos e memórias | `--scope all\|code\|memory`, `--limit/-n N`, `--rerank` (ColBERT nos casos ambíguos), `--no-vec`, `--source/-s <fonte>` |
| `cognoia digest <arquivos>` | indexa documentos grandes em trechos | `--copy-to <pasta>` (para arquivos de fora do repositório, padrão `docs/inputs`) |
| `cognoia remember` | salva uma memória | `--title`, `--kind`, `--what`, `--why`, `--where`, `--learned`, `--rejected`, `--body/-b`, `--topic`, `--target`, `--relation/-r ABOUT\|FIXED_IN\|CONSTRAINS\|OBSERVED_IN`, `--scope/-s symbol\|module\|global`, `--supersedes <id>` |
| `cognoia stale` | lista memórias `stale` e `needs_review` | `--confirm <id>` (revalida), `--supersede <id>` |
| `cognoia stats` | tamanho do grafo, hubs, memórias e tokens economizados | `--json`, `--source/-s <fonte>` |
| `cognoia ingest <origem>` | indexa outro repositório, pasta, dump do gitingest ou arquivo grande como fonte externa (grafo + FTS) | `--name/-n`, `--vec <pasta>` (repetível; `.` = tudo), `--full` |
| `cognoia sources list` / `update <nome>` / `vec <nome> [pasta]` / `remove <nome>` | gerencia as fontes externas | `update`: `--full` |
| `cognoia doctor` | diagnóstico do grafo e saúde do banco | `--health`, `--fix`, `--top/-n N`, `--include-inferred` (ciclos com ligações por palpite), `--json` |
| `cognoia diagram` | arquitetura ou, com `--data`, dados e IA | `--data`, `--mermaid`, `--json`, `--files`, `--tests`, `--output/-o <arquivo>`, `--source/-s <fonte>` |
| `cognoia impact` | símbolos alterados desde um commit e quem depende deles, com os testes a rodar | `--base/-b <commit>` (padrão `HEAD`), `--depth/-d N` (1 a 6, padrão 3), `--json` |
| `cognoia check` | o que as mudanças pioraram: ciclos novos entre arquivos e violações novas de camadas | `--base/-b <commit>` (padrão `HEAD`), `--strict` (sai com 1 se piorou), `--json` |
| `cognoia tour` | roteiro de leitura: pontos de entrada, centros de grupo e mais usados, com o motivo | `--limit/-n N` (3 a 30, padrão 12), `--json`, `--source/-s <fonte>` |
| `cognoia view` | viewer no navegador: abas Grafo, Arquitetura, Dados e IA e Questboard | `--port N` (padrão 8765), `--no-open`, `--keep-alive`, `--export <arquivo.html\|.svg>`, `--source/-s <fonte>` |
| `cognoia setup <agente>` | instala skill, MCP e hooks | `claudecode`, `codex`, `cursor`, `gemini`, `antigravity`, `qwen`, `roo`, `cline`, `continue` |
| `cognoia hooks git install` / `uninstall` | git hooks `post-commit`, `post-checkout` e `post-merge` que mantêm o índice em dia | |
| `cognoia sync export` / `import` | memórias em JSONL ou chunks para o Git | `--file/-f`, `--format jsonl\|chunks` |
| `cognoia memory topics` / `suggest-topic` / `compare` / `judge` | curadoria de tópicos e versões | `suggest-topic`: `--kind`, `--target`; `judge`: `--verdict`, `--topic` |
| `cognoia memory handoff` | mostra ou grava o handoff da sessão | `--goal`, `--discovery`, `--done`, `--next`, `--file` |
| `cognoia memory review` / `verify` / `usage` | memórias não verificadas, aprovação e uso | `verify`: `<ids>` ou `--all`; `usage`: `--json` |
| `cognoia eval add` / `run` | mede a qualidade da busca | `add`: `--expect/-e`, `--scope`, `--file/-f`; `run`: `--modes fts,hybrid,rerank`, `--limit/-k N`, `--misses`, `--json`, `--file/-f` |
| `cognoia eval generate` | gera perguntas de avaliação com um LLM local (Ollama) | `--code/-n N`, `--memories/-m N`, `--model`, `--lang pt\|en`, `--seed`, `--out/-o`, `--append` |
| `cognoia quest post` / `board` / `show` / `claim` / `submit` / `approve` / `reject` / `release` / `block` / `reopen` / `cancel` / `note` / `reviewer` / `setup` / `stats` | questboard: missões entre agentes (`submit` confere a branch no Git; `stats`: placar por agente) | `post`: `--body/-b`, `--accept/-a`, `--to`, `--priority/-P 0-4`, `--parent`, `--target/-t`, `--type`, `--complex`, `--reviewer`; `setup`: `--type nome=agente`; `board`: `--all`, `--json`; `reviewer ID <nome>`; `submit`: `--result/-r`, `--branch`; os demais: `--note/-n`; todos: `--as <agente>` |
| `cognoia quest run` / `clean` | executor: um agente CLI faz as missões `--to local` (ou `--to codex` etc., com `[quest_agents]`), cada uma na sua worktree | `run [ID]`: `--to`, `--review` (revisa o que os outros fizeram), `--model`, `--agent`, `--test`, `--timeout`, `--context`, `--once`, `--watch`, `--interval`, `--as`; `clean ID`: `--delete-branch` |
| `cognoia uninstall` | remove o Cognoia do projeto | `--yes/-y`, `--keep-data` |
| `cognoia mcp` / `cognoia hook <evento>` | servidor MCP e hooks, chamados pelos agentes (não precisa rodar à mão) | |

### Servidor MCP (8 tools consolidadas, 9 com o questboard)

Iniciado automaticamente pelos agentes via `cognoia mcp`:

| Tool | Função |
|---|---|
| `inspect_context` | contexto de um símbolo e seus vizinhos; com o id de uma memória, devolve o texto completo dela |
| `query_brain` | busca em símbolos e memórias |
| `trace_path` | caminho entre dois símbolos |
| `graph_overview` | `stats`, `hubs`, `clusters`, `diagnostics`, `architecture`, `data`, `health`, `impact` (git diff), `tour` |
| `remember` | salva memória com `what`/`why`/`where`/`learned` e `topic_key` |
| `session_summary` | handoff de fim de sessão |
| `memory_ops` | `history`, `confirm`, `supersede`, `topics`, `suggest_topic`, `compare`, `judge` |
| `sources` | fontes externas: `add` (pasta, URL git, dump do gitingest ou arquivo; roda em segundo plano), `status`, `list`, `vec` (vetores para uma pasta) |
| `quest` | questboard (só quando o quadro existe): `board`, `show`, `post`, `claim`, `note`, `submit`, `approve`, `reject`, `release`, `block`, `cancel` |

`inspect_context`, `query_brain`, `trace_path` e `graph_overview` aceitam `source="<nome>"` para consultar uma fonte externa em vez do projeto.

Resultados de código vêm sempre só da branch atual; memórias valem em todas as branches. Memórias não verificadas aparecem com `verified: false` e o conteúdo retido.

---

## Créditos e Licença

Inspirado pela união dos conceitos de duas ferramentas open-source: **Graphify** (Graphify-Labs, Apache-2.0 / MIT) e **Graft** (AEndrix03, Apache-2.0). O Memory Protocol, o handoff de sessão, os tópicos e a curadoria de memórias adaptam conceitos do **Engram** (Gentleman-Programming, MIT). Distribuído sob **Apache-2.0** (ver [LICENSE](LICENSE) e [NOTICE](NOTICE)).
