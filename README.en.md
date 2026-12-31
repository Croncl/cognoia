# Cognoia

[Português](README.md) · **English** · [简体中文](README.zh-CN.md)

**Structural code graph + versioned episodic memory + local multi-representation embeddings for coding agents.**

Cognoia combines, in a single local-first tool, tools that help AI agents redo less work:

- **Structural map**: deterministic local parsing with Tree-sitter (~40 languages, including `.ipynb`), linking functions, classes, imports, SQL schemas and documentation into a queryable graph. Zero LLM tokens spent on code.
- **Documents on demand**: Markdown, text, RST and PDF become ~600-token chunks linked to the code they mention; the agent fetches only the chunk that matters instead of reading the whole manual (`cognoia digest`).
- **Versioned persistent memory**: a local record of architectural decisions, bug fixes, pitfalls and business rules, with temporal versioning (`supersedes_id`), topic grouping (`topic_key`), confidence filtering and automatic staleness detection anchored in Git (`stale` vs `needs_review`).

**What has been measured so far:** the clear gain is remembering, in a new session, what was decided in another one; with many accumulated decisions, at a lower cost than a `NOTAS.md`. On code search, the benchmark showed no token saving. See [when it is worth it](#when-it-is-worth-it).

---

## Operating modes

- **Light mode (`--no-vec`)**: Tree-sitter + FTS5 only. No extra download, works right away.
- **Standard mode**: Tree-sitter + FTS5 + local BGE-M3 (dense + sparse, native dimension `1024`, configurable in `.cognoia/config.toml`).
- **Team mode (`--mode team`)**: same as standard, plus incremental export of memories to `.cognoia/memories.jsonl` or to compressed chunks in `.cognoia/chunks/`.

---

## Command guide

A summary of each step. The details are in the sections below.

**1. Install Cognoia on the machine (once)**

```bash
uv tool install "cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia"   # CPU; [vec] for GPU, no search extra = text only
cognoia --help                                                                      # checks it is on PATH
```

**2. Activate in a project (once per project)**

```bash
cd /path/to/project
cognoia init                # indexes, sets up Claude Code (MCP + skill + hooks) and installs the git hooks
cognoia init --no-vec       # the same, in light mode (no vector search)
cognoia doctor              # checks that everything is fine
```

After `init`, open a **new session** of the agent in the project folder and approve the `cognoia` MCP server when it asks.

**3. Connect the agents**

`cognoia init` already sets up Claude Code. For the others, run one `setup` per agent in the project folder:

| Agent | Command | What is written | Then |
|---|---|---|---|
| Claude Code | `cognoia setup claudecode` | `.mcp.json`, skill, hooks, block in `CLAUDE.md`, `/cg` | new session; approve the MCP server and check with `/mcp` |
| Codex | `cognoia setup codex` | `.codex/config.toml` (with `COGNOIA_AGENT=codex`), skill, block in `AGENTS.md` | trust the project in Codex |
| Qwen Code | `cognoia setup qwen` | `.qwen/settings.json` (MCP with `COGNOIA_AGENT=qwen` + hooks), skill, `AGENTS.md` | approve the hooks in the first interactive session |
| Roo Code | `cognoia setup roo` | `.roo/mcp.json` (with `COGNOIA_AGENT=roo`), `.roo/rules/cognoia.md` | reload the editor window |
| Cline | `cognoia setup cline` | `.clinerules/cognoia.md` and a `cognoia-<folder>` entry in Cline's global MCP file (`~/.cline/data/settings/cline_mcp_settings.json`), with `COGNOIA_AGENT=cline` | open Cline once before the setup (the global file is written only if its folder exists) |
| Continue | `cognoia setup continue` | `.continue/mcpServers/cognoia.yaml` (with `COGNOIA_AGENT=continue`), `.continue/rules/cognoia.md` | reload the editor window; MCP tools only show up in Agent mode |
| Cursor, Gemini CLI, Antigravity | `cognoia setup cursor` / `gemini` / `antigravity` | see [Other agents](#other-agents) | new session |

The MCP files hold the project's absolute path: keep them out of Git and run `setup` again if the folder moves. `cognoia uninstall` undoes everything (with a backup of the memories).

**4. Upgrade Cognoia and redo the analyses**

One command updates Cognoia itself and every project on this machine, asking before each step (ADR-085):

```bash
cognoia upgrade                              # the command + every project registered by init
cognoia upgrade --scan ~/Projects            # also finds projects set up before the registry existed
cognoia upgrade --dry-run                    # only shows what it would do
cognoia upgrade --source github --yes        # reinstall from GitHub, no questions
cognoia upgrade --no-tool -p ~/Projects/app  # refresh one project only, leave the command alone
```

Editable install: `git pull --ff-only` in the checkout and `uv tool install --force -e`. GitHub install: reinstalled from there. Installed extras are kept. Each project is refreshed with the new `cognoia init`: it sets up the agents in `setup_agents` (below), and Git hooks are reinstalled only where they were. Reopen the agent sessions afterwards.

**Machine settings, for every project (ADR-087).** Agents, questboard runners and the GPU belong to the machine, not to a project. Put them in `~/.config/cognoia/config.toml`. Every project inherits them, and the project's `.cognoia/config.toml` wins key by key. `[quest_agents]` and `[quest_roles]` merge by name.

```toml
questboard = true
quest_exclusive = "gpu"                                      # one local runner at a time (ADR-084)
setup_agents = ["claudecode", "codex", "qwen", "roo", "continue"]  # init sets them up in every project

[quest_agents.codex]
cmd = "codex exec --sandbox workspace-write -"
```

Only these machine keys count there (`questboard`, `quest_agent_cmd`, `quest_timeout_min`, `quest_context_tokens`, `quest_exclusive`, `quest_lead`, `quest_cross_review`, `review_memories_from`, `setup_agents`, `quest_roles`, `quest_agents`). `quest_test_cmd` stays in each project. The agents' local files (`.mcp.json`, `.codex/config.toml`, etc.) go into the project's `.gitignore`.

Step by step, if you prefer:

```bash
uv tool upgrade cognoia      # new version of the command (editable install: uv tool install --force -e ".[mcp,viewer,onnx]")
cd /path/to/project
cognoia init                 # keeps config and memories; refreshes the index, skills, hooks and MCP of the agents already set up
cognoia doctor --fix         # checks and repairs the database if needed
cognoia index --full         # only to rebuild the graph from scratch
cognoia stale                # memories the code change may have made stale
```

If the way of indexing changed in the new version, the index is rebuilt by itself on the first `init` or `index`. On a new computer, do steps 1 and 2: the versioned memories (`.cognoia/memory.db`) come with `git clone`/`git pull`.

**5. Add agents to the quest board and delegate**

The questboard is the board of quests that one agent (or you) posts and others do. Each quest is addressed to an agent name: `local`, `codex`, `roo`, `cline`...

```bash
# post
cognoia quest post "Type X in foo.py" --to local -t src/foo.py -a "line ~40: annotate the return; ruff clean"
cognoia quest board                         # see the board

# headless runners (work alone, one worktree per quest)
cognoia quest run --to local --watch        # local model (quest_agent_cmd in .cognoia/config.toml)
cognoia quest run --to codex --watch        # Codex ([quest_agents.codex] in config.toml)

# chat agents (Roo Code, Cline, Claude Code...): through MCP
#   ask in the chat: "take the next quest" → claim → worktree quest/Q-NNN → commit → submit

# review (never your own quest) and integrate
cognoia quest show Q-007
cognoia quest approve Q-007 --note "ok"     # or: cognoia quest reject Q-007 --note "what is missing"
git merge quest/Q-007 && cognoia quest clean Q-007 --delete-branch
```

To delegate from Claude Code to Cline terminals, follow the [step by step](#delegating-from-claude-code-to-cline-terminals-step-by-step).

To add a new headless runner, add `[quest_agents.<name>]` with its `cmd` to `.cognoia/config.toml` and run `cognoia quest run --to <name>`. For a chat agent, `cognoia setup <agent>` is enough. Details in [Questboard](#questboard-missions-between-agents).

---

## Installation (development)

```bash
uv sync --extra dev
```

Optional extras defined in `pyproject.toml`: `onnx` (CPU int8 BGE-M3, no `torch`), `vec` (`FlagEmbedding` + `torch`), `watch`, `docs`, `sql`, `mcp`, `viewer`.

> If you move or rename the project folder, recreate the environment (`rm -rf .venv && uv sync --extra dev`): the `.venv` scripts store the old absolute path.

---

## Using it with Claude Code

### 1. Install the `cognoia` command (once per machine)

Claude Code runs the `cognoia` command from the PATH, so it must be installed globally.

**To use it** (straight from GitHub, no clone):

```bash
uv tool install "cognoia[mcp,viewer,onnx] @ git+https://github.com/Croncl/cognoia"
# vector search on the CPU (ONNX int8, no torch, ~0.65 GB). Alternatives:
# with a GPU (FlagEmbedding + torch, ~6.5 GB, ~2 points more hits): "cognoia[mcp,viewer,vec] @ git+https://github.com/Croncl/cognoia"
# no vectors, text search only (FTS5): "cognoia[mcp,viewer] @ git+https://github.com/Croncl/cognoia"
cognoia --help                                  # confirms it is on the PATH
```

To update later: `uv tool upgrade cognoia`.

**To develop it** (from a clone):

```bash
cd /path/to/cognoia
uv tool install --force -e ".[mcp,viewer,vec]"   # or [onnx] for the lightweight build without torch
```

The `-e` (editable) flag makes the command use the code in this folder, so code changes apply immediately. **If you move or rename the folder, run `uv tool install` again.**

### 2. Enable it in a project (once per project)

In the folder of the project Claude will work on, **a single command**:

```bash
cognoia init --no-vec          # light mode; without --no-vec, vector search is enabled
```

It does everything it can on its own:

- indexes the code (`.cognoia/`) and adds Cognoia's local files to `.gitignore`;
- configures Claude Code (skill, MCP server and hooks), the same as `cognoia setup claudecode`;
- installs the git hooks, which keep the index up to date after commits and checkouts.

Cognoia detects an NVIDIA (CUDA) or Apple (MPS) GPU by itself. Without either, embeddings run on the CPU in small batches and in blocks of 512 symbols written one at a time, so peak RAM stays around 3 GB whatever the repository size. The batch is 16 snippets with 8 GB or more of free RAM, 8 with 4 GB and 4 below that. To keep the editor responsive, Cognoia uses half the cores the process may use (respecting CPU affinity and container limits). You can tune this with `COGNOIA_EMBED_BATCH` (batch size) and `COGNOIA_EMBED_THREADS` (CPU threads).

Reading the files (tree-sitter) runs in parallel when there are 200 or more files to process, with up to 8 processes (cores − 1). The result is the same as reading them one by one. If the system does not allow new processes, Cognoia goes on serially by itself. Tune it with `COGNOIA_INDEX_WORKERS` (`1` turns parallelism off). Measured on the Linux `kernel/` folder: 30.4 s with 1 process, 21.1 s with 8 ([ADR-058](DECISIONS.md)). Finding imports got lighter too: it skips the parts of the syntax tree that cannot hold an import (for example, the body of a C function with no `#include`) and yields the same imports. On 8.5 thousand kernel files it went from 18 s to 0.4 s ([ADR-068](DECISIONS.md)).

On huge repositories (the Linux kernel has 97 thousand files), the graph is written in blocks of 500 files. If indexing stops halfway, what was written stays in the database, and the next `cognoia index` (or `cognoia sources update`) picks up where it stopped: files already written are skipped (only re-read to link edges) and just the rest is written, with no gigabyte-sized WAL file and nothing lost. Writing each file no longer scans the whole symbol table either, which made ingest slow down as it grew; on a kernel subset, a `--full` over an existing index went from ~120 s to 30 s. The whole kernel (79 thousand indexable files, 1.08 million symbols, 3.3 million links) now indexes from scratch in 9.5 minutes, peaking at 5.6 GB of memory; before, it never finished ([ADR-070](DECISIONS.md), [ADR-071](DECISIONS.md)). Reindexing files already written is cheap too: lexical search (FTS5) deletes the old row straight by its position instead of reading the whole table. On a kernel subset with 94 thousand symbols, reindexing 500 changed files went from 83 s to 49 s, and a `--full` over an existing index costs the same as on an empty database. SQLite also got a 64 MB page cache per connection (2 MB before), which took another 13% off a full index ([ADR-068](DECISIONS.md)). Writing vectors for a large folder no longer scans the vector table for each symbol either: at 50 thousand vectors each one cost ~200 ms and now costs ~2 ms ([ADR-069](DECISIONS.md)). Databases from older versions are converted automatically the first time they are opened; `cognoia doctor --fix` redoes that conversion if anything drifts.

At the end it shows a **Status**: ✓ for what is ready and **!** for what only you can do, with the exact command. For example:

```
Status
 ✓ Index ready: 1199 symbols.
 ✓ Agent setup up to date: claudecode (skill, MCP server, hooks).
 ✓ Git hooks installed: the index updates by itself after commits and checkouts.
 ! Add to .gitignore (they hold this machine's paths): .mcp.json, .claude/settings.json
 ! Open a NEW Claude Code session in this folder (in VS Code/VSCodium: close and reopen ...) and check with /mcp ...
 ! Recommended: semantic search (1199 symbols: text search starts to miss; Portuguese names: ...). Run: cognoia init --mode standard ...
```

In light mode, the Status looks at the project and **does or does not recommend** vector search: it recommends it from 500 symbols up, with a lot of documentation or notebooks, or with non-English names (semantic search links other languages to English); otherwise it says light mode is enough.

Options: `--agent codex|cursor|gemini|antigravity|qwen|roo|cline` (another agent) or `--agent none` (no agent), and `--no-git-hooks`.

**To update, run `cognoia init` again.** In a project that is already enabled it keeps `config.toml` and the memories, changes only the options you pass, updates the index, and refreshes the skill, the hooks of the agents already configured, and the git hooks. If a new Cognoia version changed how indexing works, the index is rebuilt automatically, including by `cognoia index` and by the git hooks.

For Claude Code, five things are created in the project:

| File | Purpose |
|---|---|
| `.mcp.json` | registers the `cognoia` MCP server (the 8 tools) |
| `.claude/settings.json` | `SessionStart`, `UserPromptSubmit` and `PreToolUse` hooks |
| `.claude/skills/cognoia/SKILL.md` | the Memory Protocol: when and how Claude should use memory |
| a block in `CLAUDE.md` | the project rule "use the graph before grep/sed", which Claude reads every session (the rest of your `CLAUDE.md` is left alone) |
| `.claude/commands/cg.md` | the `/cg <question>` command, which makes Claude answer through the graph (if you already have your own `cg.md`, it is left alone) |

`.mcp.json` and `.claude/settings.json` contain the project's absolute path. Keep them out of Git, and run `setup` again if the folder moves.

### 3. Start

Open a **new Claude Code session** in the project folder (in VS Code: `Ctrl+Shift+P` → *Developer: Reload Window*). The first time, Claude Code asks whether you approve the `cognoia` MCP server from `.mcp.json`. **Approve it.**

There is nothing to start by hand: Claude Code launches the MCP server and calls the hooks by itself.

### 4. How to tell it is working

**In the chat**, Cognoia shows a line when it kicks in (the messages are in Portuguese):

```
🧠 Cognoia ativo · branch main · 493 símbolos · 12 memórias · dica: /cg <pergunta> responde pelo grafo (~6x menos leitura)
🧠 Cognoia: contexto do grafo injetado (~180 tokens)
```

- The first one appears **at the start of every session** and also after a context compaction.
- The second one appears when your prompt mentions symbols the graph recognizes with confidence.

### Long conversation warning

Claude Code re-reads the whole conversation on every step, so a large one makes everything after it more expensive. When the context passes 120k tokens, Cognoia says so on your next message (and asks the agent to repeat it in one line):

- **The next task is unrelated to this one:** ask the agent to save the handoff and open a new conversation.
- **It continues this one:** use `/compact`.

The warning repeats for every further 60k tokens. To change the limit, or turn it off with `0`, set `context_warn_tokens` in `.cognoia/config.toml`. The size comes from the Claude Code transcript; other clients get no warning.

After a compaction Cognoia sends the global rules again, but not the handoff: Claude's own summary already covers the conversation, and the branch's latest handoff may be another agent's.

Tool calls (`query_brain`, `inspect_context`, `remember`, …) also show up in the chat like any other tool.

**Quick checks:**

| Where | Command | Expected |
|---|---|---|
| Claude Code | `/mcp` | `cognoia` **connected**, 8 tools |
| Terminal | `claude mcp list` | `cognoia: ✓ Connected` |
| Terminal | `cognoia doctor --health` | everything `ok` |
| Terminal | `cognoia stats` | symbols, memories and estimated token savings |
| Browser | `cognoia view` | Grafo (symbols, memories and history), Arquitetura (with folder drill-down, calls per arrow and impact), Dados e IA and Questboard tabs (quests by status and area, with agent and model; stops 30 s after you close the tab) |

### 5. Day to day

**For questions about the code, use `/cg`:**

```
/cg at what point does it decide to query the RAG or other sources?
```

`/cg` makes Claude answer through the graph: it locates with `query_brain`, gets the exact lines with `inspect_context` and reads only that range. On one question measured in the `previdIA_MBA` project, with the same answer: **~3,900 characters read with `/cg` versus ~23,900 without**. Writing "com cognoia" ("with cognoia") in the message has the same effect. For the effect over full sessions, see the [benchmark results](#benchmark-results).

Why a command: in real tests, Claude only used the graph when the request came in the message. The hook's warning, refusing the first `grep`, and the rule in `CLAUDE.md` were all ignored (see DECISIONS, ADR-030 to ADR-032). The rule and the warning stay on, since they cost nothing, but the reliable path is `/cg`. The start of each session reminds you of it: `🧠 Cognoia ativo · ... · dica: /cg <pergunta> responde pelo grafo`.

The rest happens by itself:

- **automatic recall:** on each of your messages, Cognoia injects up to 3 relevant items (symbols you mentioned, or snippets that share a good part of the question's words, `recall_min_score` in `config.toml`) with file and lines. Messages without content ("ok", "yes") and automatic notifications (a background task finishing) get nothing, and an item already sent in the session is not sent again; the handoff is also sent once per session;
- **guard:** if Claude explores with `grep`/`sed`/`cat` before querying the graph, it gets a warning (at most 2 per session). To refuse the first attempt, set `guard_mode = "deny_once"` in `.cognoia/config.toml` (or `"off"` to disable it);
- **memories:** when it solves something non-obvious (a decision, bug, pitfall, business rule), Claude saves a memory in the What / Why / Where / Learned format with `remember`;
- **handoff:** when it finishes a long piece of work, it writes a handoff with `session_summary`, which the next session receives automatically.

You can also ask directly: *"save this as a memory"*, *"write the session handoff"*, *"what does Cognoia know about auth?"*.

### Enabling vector search (optional)

Light mode (FTS5) already works well. To add BGE-M3 semantic search, edit `.cognoia/config.toml`:

```toml
mode = "standard"
use_vec = true
```

`mode = "standard"` (the `cognoia init` default) only turns vector search on in the config: neither `init` nor `index` installs packages. Without the `[onnx]` or `[vec]` extra installed, search is text-only (FTS5), and `init` and `index` say so with the install command. Once the extra is installed, a plain `cognoia index` encodes the vectors that were left out.

The `[onnx]` extra works with `tokenizers` 0.x and 1.x (1.0 changed the API) and sets no upper version bound, so it does not clash with other apps in the same environment that already use 1.x. To catch the next break of this kind before users do, the workflow `.github/workflows/deps-upgrade.yml` runs every Monday (or on demand from the Actions tab): it upgrades everything with `uv lock --upgrade` and runs the tests. It commits nothing; if it fails, GitHub sends an email.

Then run `cognoia index --full`. The first time, the model is downloaded from HuggingFace into the cache (`$HF_HOME`). There are two backends for the same BGE-M3:

| Extra | Backend | Install size | Quality (hit@6, 265 questions over 4 repos) | CPU speed |
|---|---|---|---|---|
| `[vec]` | `FlagEmbedding` + `torch`, model `BAAI/bge-m3` | ~6.5 GB (torch 1.2 GB + CUDA libraries 3.0 GB + model 2.2 GB) | 163/265 (61.5%) | baseline; uses a GPU if present |
| `[onnx]` | ONNX Runtime int8, model `gpahal/bge-m3-onnx-int8` | ~0.65 GB (runtime 85 MB + model 560 MB) | 157/265 (59.2%) | encodes 2 to 8x faster, ~100 ms per query |

Measured on Cognoia itself (Python), leveldb (C++), tokio (Rust) and vue (TypeScript), with questions generated by `cognoia eval generate`. The ONNX loss is concentrated in two of them (leveldb −3, Cognoia −3); on tokio and vue both backends tie. Use `[onnx]` when disk space or the lack of a GPU matters more than ~2 points of hits.

`embedding_backend = "auto"` (the default) uses `FlagEmbedding` when it is installed and ONNX when only ONNX is; to force one, pin `embedding_backend = "onnx"` or `"flagembedding"` in `.cognoia/config.toml`. Vectors from one backend do not work with the other: after a switch, the next `cognoia index` drops and re-encodes every vector, and until then search runs lexical-only (FTS5) instead of comparing vectors from different spaces. The first indexing computes vectors for all the code; after that, commits reprocess only the changed files, and a **new branch reuses the vectors of files identical** to those of a branch already indexed, so it is ready in seconds.

### Other agents

`cognoia setup <agent>` accepts `claudecode`, `codex`, `cursor`, `gemini`, `antigravity`, `qwen`, `roo` and `cline`. What each one gets:

| Feature | Claude Code | Codex | Cursor | Gemini CLI | Antigravity | Qwen Code | Roo Code | Cline |
|---|---|---|---|---|---|---|---|---|
| Skill / Memory Protocol rules | ✓ skill | ✓ skill | ✓ `.cursor/rules` | ✓ skill | ✓ skill | ✓ skill | ✓ `.roo/rules` | ✓ `.clinerules` |
| MCP server (8 tools) registered | ✓ `.mcp.json` | ✓ `.codex/config.toml` | ✓ `.cursor/mcp.json` | ✓ `.gemini/settings.json` | ✓ `.agents/mcp_config.json` | ✓ `.qwen/settings.json` | ✓ `.roo/mcp.json` | ✓ global ² |
| Session-start hook (status + handoff) | ✓ | — ¹ | — ¹ | ✓ | — ¹ | ✓ | — | — |
| Automatic recall on each prompt | ✓ | — | — | — | — | ✓ | — | — |
| Guard before Grep/Read | ✓ | — | — | ✓ | — | ✓ | — | — |
| Instruction block in `AGENTS.md` | — | ✓ | — | — | ✓ | ✓ | — | — |
| Reindexing through git hooks | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

² Cline reads MCP servers only from its global file `~/.cline/data/settings/cline_mcp_settings.json`. Each project gets a `cognoia-<folder>` entry in it, and `uninstall` removes only the project's.

¹ Without hooks, the MCP server itself sends the rules at `initialize` and the last handoff on the first tool call (ADR-041).

Any other agent with MCP support works too: register a server with the command `cognoia mcp --path /path/to/project`.

**Codex:** the project's `.codex/config.toml` only applies once the project is trusted in Codex; if the tools do not show up, register globally with `codex mcp add cognoia -- cognoia mcp --path /path/to/project`.

**Qwen Code** (tested with 0.28.4): approve the server once with `qwen mcp approve cognoia` (then `qwen mcp list` shows *Connected*) and approve the hooks in the first interactive session, when Qwen asks. Without that approval Qwen does not run project hooks.

In Antigravity, everything lives in the project's `.agents/` folder (skill in `.agents/skills/cognoia/` and server in `.agents/mcp_config.json`), which it reads for that workspace. Open the project folder as the workspace; if the tools do not show up, restart Antigravity or register the server globally with `agy mcp add cognoia -- cognoia mcp --path /path/to/project`. Setup also removes old entries that earlier Cognoia versions wrote to `~/.gemini/antigravity/mcp_config.json`.

### What Cognoia changes in the project

Cognoia **never changes your code**: it only reads files to build the graph. These are the files it creates or changes:

| Item | Created by | Commit to Git? |
|---|---|---|
| `.cognoia/config.toml` | `init` | yes (project configuration) |
| `.cognoia/memory.db` | `init` | yes, if you want to share the memories with the team |
| `.cognoia/structure.db`, `session_state.json` | `init` / hooks | no (rebuilt at any time; also holds the local memory-usage log) |
| `.cognoia/trust.json` | when memories are created or approved | **never** (this machine's approvals) |
| `.cognoia/eval.jsonl` | `eval add` | yes (the team's evaluation questions) |
| `.cognoia/eval.generated.jsonl` | `eval generate` | yes (generated questions, so everyone measures the same) |
| lines in `.gitignore` | `init` | yes |
| `.mcp.json` | `setup claudecode` | no (contains an absolute path) |
| hooks in `.claude/settings.json` | `setup claudecode` | no (contains an absolute path) |
| `.claude/skills/cognoia/SKILL.md` | `setup claudecode` | optional |
| `COGNOIA` block in `CLAUDE.md` | `setup claudecode` | yes (a project rule, no machine paths) |
| `.claude/commands/cg.md` | `setup claudecode` | yes (a project command, no machine paths) |
| `COGNOIA HOOK` blocks in `.git/hooks/post-commit`, `post-checkout`, `post-merge` (or the `core.hooksPath` folder) | `hooks git install` | no (they live outside Git) |

`setup` **adds** its hooks and MCP server to those the project already has; nothing of yours is deleted.

### Removing it from a project

In the project folder:

```bash
cognoia uninstall
```

The command shows what it will remove, asks for confirmation and then:

1. **Saves the memories** to `cognoia-memories-backup.jsonl` at the project root.
2. Removes Cognoia's skill, MCP server and hooks **from every agent** (Claude Code, Codex, Cursor, Gemini, Antigravity, Qwen), keeping your own settings in those files.
3. Removes Cognoia's blocks from the git hooks, keeping your scripts.
4. Removes the `.cognoia/` lines from `.gitignore`.
5. Deletes the `.cognoia/` folder.

Your code is not touched.

| Option | Effect |
|---|---|
| `--yes` / `-y` | does not ask for confirmation |
| `--keep-data` | keeps the `.cognoia/` folder (graph and memories) |

Afterwards, open a new agent session so it stops loading Cognoia. To restore the memories in a project where Cognoia is reinstalled, use `cognoia sync import --file cognoia-memories-backup.jsonl`.

To uninstall the command from the machine (affects every project): `uv tool uninstall cognoia`.

### Common problems

| Symptom | Likely cause | Fix |
|---|---|---|
| `/mcp` shows `cognoia` failing | command installed from another folder, or an old path in `.mcp.json` | `uv tool install --force -e ".[mcp,viewer,vec]"` and `cognoia setup claudecode` |
| No 🧠 line at session start | hooks not installed, or session opened before `setup` | `cognoia setup claudecode` and open a new session |
| `0 símbolos` (0 symbols) | current branch never indexed | `cognoia index` |
| Schema or FTS warning | update through `git pull` | `cognoia doctor --health --fix` |
| `🔒 N memórias não verificadas` (N unverified memories), or memories that never reach the agent | memories from elsewhere, or created before this version | `cognoia memory review` and `cognoia memory verify` |
| `remember` refuses to save ("looks like it contains a secret") | the text has a key, token or password | describe where the secret is, without the value |
| `remember` or `query_brain` fail with `database is locked` right after a commit | versions before ADR-063 held the write lock while the `post-commit` hook computed vectors | update Cognoia (`uv tool install --force -e ".[mcp,viewer,vec]"`) |

---

## Large documents, PDFs and instructions

Instead of the agent reading a 200-page manual (tens of thousands of tokens), Cognoia cuts the document into chunks of at most ~600 tokens and stores each one in the graph:

- **Markdown:** one chunk per section (`#`), split when the section is long.
- **Text and RST:** sections from underlined titles (`====`, `----`); without titles, chunks by paragraph.
- **PDF:** one page per chunk, with the section title taken from the PDF's bookmarks when there are any: `Authentication · p12`.
- Code names mentioned in the text (`` `refresh_token` ``, `refresh_token()`, `TokenService`) become `DOCUMENTS` links to the symbol, so `inspect_context` on the function shows the manual page about it, and the other way round.

The agent calls `query_brain("rate limits")`, gets the chunks with `pages`/`lines`, and `inspect_context(<id>)` returns **that chunk's text**. Example: this repository's `DECISIONS.md` is ~17.6k tokens; it becomes 52 chunks linked to 65 symbols.

Documents placed in the repository are indexed on their own. For a new file, use `cognoia digest`:

```bash
cognoia digest docs/requirements.pdf            # already in the repository
cognoia digest ~/Downloads/spec.pdf             # from outside: copied to docs/inputs/ and indexed
cognoia digest spec.pdf --copy-to docs/specs    # another folder
```

It shows how many chunks and pages went in, the estimated tokens, how many code symbols were linked and the outline with ids, and warns when something could not be read.

| Input | Status |
|---|---|
| `.md`, `.markdown`, `.txt`, `.rst` | ✓ sections + chunks, links to code |
| `.pdf` with text | ✓ per page, bookmark titles, links to code |
| scanned `.pdf` (images only) | ✗ needs OCR first: `ocrmypdf in.pdf out.pdf`, then `cognoia digest out.pdf` |
| password-protected `.pdf` | ✗ reported; remove the password first |
| `.docx`, `.pptx`, `.xlsx`, HTML | ✗ convert to PDF or Markdown |
| Tables and images inside a PDF | partial: a table becomes running text; images are ignored |

Limits: `max_doc_bytes` (64 MiB) for documents and `max_file_bytes` (1 MiB) for code, in `.cognoia/config.toml`. Why this lives in Cognoia rather than in a separate server, and why OCR stays out: [ADR-044](DECISIONS.md).

## External sources: another repository, folder or large dump as a graph

To analyze code that is not part of the project (a library, another repository, a [gitingest](https://gitingest.com) dump, a huge file), pasting the text into the conversation spends the context reading all of it. With `cognoia ingest` it becomes a graph of its own, and the agent queries only the parts it needs, with the same tools as the project ([ADR-054](DECISIONS.md)).

```bash
cognoia ingest https://github.com/redis/redis.git          # git URL (shallow clone)
cognoia ingest ~/projects/other-lib --name lib              # local folder
cognoia ingest ~/Downloads/digest.txt --name repo-x         # gitingest .txt dump
cognoia ingest ~/Downloads/dump.sql                         # single large file
cognoia ingest https://github.com/torvalds/linux.git --vec fs/ext4   # with vectors for one folder

cognoia sources list                     # sources, nodes and folders with vectors
cognoia sources update redis             # pulls the repository again and updates the graph
cognoia sources vec redis src            # search by meaning in one folder (low priority)
cognoia sources remove redis

cognoia query "event loop" --source redis
cognoia stats --source redis
cognoia view --source redis              # viewer; large sources open on the Arquitetura tab
cognoia diagram --source redis
```

**How it works.**
- Each source lives in `~/.local/share/cognoia/sources/<name>/` (or `$COGNOIA_SOURCES_DIR`), with the copy or clone in `tree/` and the databases in `data/`. Nothing is written to the original folder, and the project's graph is never mixed with the source's.
- **By default only the graph and text search (FTS)**, which are fast: all of Redis (1,572 files, 16.5k nodes) takes 19 s and 235 MB. Vectors run on the CPU (about 1 symbol per second), so they are added later, **per folder**, with `sources vec` or `--vec`, at low priority so the machine stays usable. If interrupted, it resumes where it stopped.
- A gitingest `.txt` is recognized by its `FILE:` headers and unpacked back into files.

**From the agent (MCP).** It is not automatic: the agent calls the `sources(action="add", origin="<path or URL>")` tool, which runs in the background and answers right away. Then `sources(action="status", name=...)` shows progress, and `query_brain(..., source="redis")`, `inspect_context(..., source="redis")` and so on query the source. When you paste a very large message (40,000 characters or more), the Claude Code hook reminds the agent to suggest, once, giving the path or URL instead of the text.

## ECC skills alongside Cognoia

[ECC](https://github.com/affaan-m/ECC) ships hundreds of skills, agents and hooks for Claude Code. Installed whole, it competes with Cognoia: it has its own memory and code-exploration skills, hooks on every event (one blocks the first edit until the model lists importers and public API, which `inspect_context` already answers) and thousands of tokens of always-loaded descriptions per session. `integrations/ecc/install.sh` installs only a compatible subset:

- 10 workflow skills in `~/.claude/skills`: `tdd-workflow`, `verification-loop`, `e2e-testing`, `git-workflow`, `conventional-commit-review`, `delivery-gate`, `python-patterns`, `python-testing`, `context-budget`, `strategic-compact`;
- a block in the global `~/.claude/CLAUDE.md`, between `<!-- cognoia-ecc:start -->` and `<!-- cognoia-ecc:end -->`: Cognoia comes first for finding and explaining code and for memory; ECC handles testing, verification, review and commits; lessons go to `remember`; security review is Claude Code's own `/security-review`.

It installs no hooks, agents, rules or plugin, and none of the memory and exploration skills (`continuous-learning`, `code-tour`, `repo-scan`, `codebase-onboarding`, `iterative-retrieval`...). ECC is fetched at a pinned commit checked against this subset.

```bash
integrations/ecc/install.sh              # install or update; rerunning does not duplicate
integrations/ecc/install.sh --uninstall  # remove the skills and the CLAUDE.md block
integrations/ecc/install.sh --cline      # Cline: only the 2 light skills, in ~/.cline/skills (add --uninstall to remove)
ECC_REF=<commit|tag> integrations/ecc/install.sh   # another ECC version
```

The skills trigger on their own when a request matches their description ("fix it test-first" → `tdd-workflow`) or by name (`/verification-loop`). `delivery-gate` only blocks the end of a session if you register its Stop hook; the script does not.

## Questboard: missions between agents

When several agents work on the same repository (Claude Code, Qwen Code, Antigravity, Codex...), one of them (the lead) or you posts **quests** on a board, and the others take them, hand them in and review them. The board lives in `.cognoia/quests.db` in the main worktree: every worktree and every agent on the machine sees the same board. It is not committed to Git.

```bash
cognoia quest post "Round invoices half up" --to executor --accept "test_rounding passes" -P 1
cognoia quest board                      # what is open, who holds what, what awaits review
cognoia quest show Q-001                 # details and history
cognoia quest approve Q-001              # you approve (or reject --note "X is missing")
cognoia quest stats                      # scoreboard per agent: done, first try, rejections, time
```

Agents use the `quest` MCP tool (`board`, `show`, `post`, `claim`, `note`, `submit`, `approve`, `reject`, `release`, `block`, `cancel`). The tool only appears once the board exists, that is after the first `cognoia quest post`, or with `questboard = true` in `config.toml`. Until then it costs nothing in context. To ask an agent, for example: "check the cognoia board and take the next quest".

Rules, the same for every agent:

- **Lifecycle:** `open` → `claim` → `claimed` → `submit` → `review` → `approve` → `done`. `reject` sends the quest back to its holder; on the 3rd rejection it becomes `blocked` and waits for a person (`reopen`).
- **One quest, one holder:** two agents never take the same quest. The holder has a 2 h lease, renewed by each `note`. If the agent disappears, the quest goes back to the board.
- **Only the holder hands in, and nobody approves their own work.** Cancelling is for whoever posted it, or a person.
- **Who is who:** the `COGNOIA_AGENT` variable (a nickname such as `claude-1`) or, without it, the name the MCP client reports (`claude-code`, `qwen-code`...). On the CLI you are `human`; an agent using the CLI passes `--as <name>`.
- **For whom:** `--to` takes an agent, a role or `local` (the local runner, below); empty means anyone. Roles live in `config.toml`:

```toml
[quest_roles]
claude-code = "lead"
qwen-code = "executor"
antigravity = "reviewer"
```

At the start of each session, Claude Code gets one line with what waits on the board, when there is something: its own quests, quests it can take, how many wait for review and how many are blocked. For example: `QUESTS: 1 ready for qwen-1 (Q-001); 2 to review`.

**`submit` checks the hand-in in Git (ADR-088).** A chat agent describes what it did in its own words, and that does not always match the disk. `submit` (MCP tool and CLI) refuses the hand-in when:
- the branch given is the main checkout's branch (e.g. `master`);
- the branch does not exist;
- the branch has no commits beyond the base (and it says so when that branch's worktree has uncommitted changes).

Changes outside the quest's target files (`--target`) do not block the hand-in, but they show up in the result as `[submit check] ...` for the reviewer. The headless runner (`quest run`) already checks this on its own. A translation left behind shows up there too: a hand-in that changes `README.md` but not `README.en.md` is told so (tests do not catch it).

**To write a quest the agents get right:**
- **Name the symbol and the file:** say what to change and pass the files in `--target`.
- **A checkable criterion:** "every listed symbol has a correct docstring; no other line changes; tests pass".
- **A tool is not code:** write "use the inspect_context tool", never just "(inspect_context)". The runner usually starts the agent without MCP (`--safe-mode`); its prompt already says so and lists the related code.

`cognoia quest stats` shows, per agent, how many quests it finished, how many on the first try, how often it was sent back, and the median time from claim to hand-in; below the table, how many quests on the board were cancelled. Use it to decide who gets the next one. "First try" is a finished quest with no rejection, block or release. The time counts from the finisher's first `claim` to the approved hand-in, idle time included, hence the median, which a stalled quest or two barely moves.

**When to delegate.** Writing the mission and reviewing the result cost something too. In this repository 19 missions were finished, almost all small (types and docstrings): a median of 6.6 min on the local model and 0.7 min on Codex. That shows the flow works, not that it pays off. The best candidates, still to be measured, are batches of independent changes with a verifiable criterion. See the [test plan](benchmarks/vale-a-pena/README.md#parte-c-questboard) (in Portuguese).

Quests go through the same secret check as memories. Lessons that outlive the quest go to `remember`; the board is for coordination, not for keeping knowledge.

### Local runner: a local model does the `local` quests

`cognoia quest run` hands quests to a headless agent CLI (Qwen Code, opencode, aider...) pointed at a local model. For each quest posted `--to local`, the runner:

1. claims it on the board, as `local`;
2. creates a worktree just for it, `.cognoia/worktrees/Q-001` on branch `quest/Q-001`, so the agent never touches the checkout you work in;
3. writes the mission as one text: title, details, acceptance criteria, review notes, and the related code and memories from the graph. Then it runs the agent on that text, with a time limit;
4. commits what the agent left and runs the tests. Then it submits the quest for review with the diffstat, the test outcome and the end of the agent's answer.

If the agent changed nothing, the quest is blocked with a note. Nothing is merged automatically: the reviewer decides.

```toml
# .cognoia/config.toml
quest_agent_cmd = "qwen --yolo --safe-mode -m qwen3.5-4b-32k:latest --openai-base-url http://localhost:11434/v1 --openai-api-key ollama {prompt}"
quest_test_cmd = "uv run python -m pytest -q"
quest_timeout_min = 30
quest_context_tokens = 32768   # the model's context window; change it when you switch models
```

`{prompt}` becomes the mission text as one argument, and `{prompt_file}` becomes the path of a file holding it (for aider: `aider --yes-always --message-file {prompt_file}`). With neither, the text goes to stdin (`opencode run`).

```bash
cognoia quest post "Fix add() in calc.py" -a "pytest test_calc.py passes" --to local
cognoia quest run                 # does the waiting local quests, then stops
cognoia quest run --watch         # keeps waiting for new ones (every 60 s; --interval)
cognoia quest run Q-007 --agent "opencode run" --test "npm test" --timeout 15
cognoia quest show Q-001          # the result: diffstat, tests, agent summary
git diff main..quest/Q-001        # review; then approve, or reject --note "..."
git merge quest/Q-001 && cognoia quest clean Q-001 --delete-branch
```

**Models with a small window.** An agent CLI spends a good part of a 32k window on its own system prompt and tool definitions. On top of that, every file it reads and every command output stays in the window. With `quest_context_tokens` (or `--context 32768`), the mission text gets a "Context budget" section:

- the window size;
- the size, in lines and approximate tokens, of each file the mission starts from;
- advice to read files over 1/8 of the window in slices (grep for the symbol, then about 40 lines with offset/limit);
- keeping long output short, and not running the whole test suite, which the runner runs afterwards.

With a window of 32k or less, the graph context also drops from 6 to 3 items. Without the value, or with `0`, the mission is written as before. When writing missions for a small model, point at the file and line (`-t file.py`, "around line 300") and ask for one change.

**A slow local model.** With qwen-code, use `--safe-mode`, as in the example above (it turns off extensions, skills, MCP, hooks and QWEN.md; `--core-tools` is ignored in that mode). Without it, qwen-code opens every request with about 14.7k tokens of instructions, extensions and memory. On a 4B model, that is almost 2 min before the first reply. On top of that, Ollama's prefix cache was not reused between turns. Once the model had read a whole file, every request hit qwen-code's own timeout (483 s), and the quest ended with no change after 30 min. With `--safe-mode` the request only shrinks to 13.1k tokens, but the cache is reused, and the same quest finished in 4.2 min, with the first reply in 1 to 2 s from the second turn on.

The agent's output goes to `.cognoia/worktrees/Q-NNN.log` as it is produced, so it is still there if the runner stops the agent on a timeout. In that case the runner also stops the agent's child processes, so they do not keep the model busy.

**More than one runner: Codex, Claude Code...** Each name under `[quest_agents]` is a runner of its own. `cognoia quest run --to codex` takes the quests posted `--to codex` and uses that entry's command instead of `quest_agent_cmd`, without inheriting `quest_context_tokens` (Codex has a large window). The model comes from `-m`/`--model` in the command, or from `model = "..."`, and is recorded on the quest, so the board and the viewer's Questboard tab show who did what with which model.

**One local model at a time (ADR-084).** Runners whose model runs on this machine compete for GPU and RAM. Put them in one group with `exclusive = "gpu"` (or `quest_exclusive = "gpu"` for the default runner): runners of the same group never run at the same time on this machine, in any project. The one that comes later waits, before claiming a quest, and says who holds the slot. The slot is an OS lock (`flock`), so a runner that dies frees it at once. Runners of remote models stay without a group and run in parallel. Chat agents (Roo, Qwen in the editor) do not go through the slot: they run when you ask.

```toml
quest_exclusive = "gpu"            # the default runner (quest_agent_cmd, Ollama)

[quest_agents.local-qwen4]
cmd = "qwen --yolo --safe-mode --auth-type openai -m local/qwen4-35b-a3b --openai-base-url http://127.0.0.1:4000/v1 {prompt}"
exclusive = "gpu"                  # waits for the default runner to finish, and the other way round
```

**Roo Code and Cline take quests through their chat too.** Cline also has a headless CLI, used in [cross review](#cross-review-one-runner-reviews-the-other-adr-098). `cognoia setup roo` registers the MCP server in `.roo/mcp.json` with `COGNOIA_AGENT=roo` and writes the quest workflow to `.roo/rules/cognoia.md`. `cognoia setup cline` does the same with `COGNOIA_AGENT=cline`, in `.clinerules/cognoia.md` and Cline's global MCP file. Post with `--to roo` (or `--to cline`) and ask in the chat: "take the next quest". It claims, works in its own worktree (`.cognoia/worktrees/Q-NNN`, branch `quest/Q-NNN`), commits and submits for review. Continue works the same way: `cognoia setup continue` writes `.continue/mcpServers/cognoia.yaml` (with `COGNOIA_AGENT=continue`) and `.continue/rules/cognoia.md`; post with `--to continue` and ask in Agent mode.

```toml
[quest_agents.codex]
# approval_policy="never": `codex exec` has nobody to ask; the workspace-write sandbox limits what it can change
cmd = '''codex exec --sandbox workspace-write -c 'approval_policy="never"' --skip-git-repo-check -m gpt-6-luna -'''
context_tokens = 0
```

```bash
cognoia quest post "Annotate create_mcp_server's return" -t src/cognoia/agents/mcp_server.py --to codex
cognoia quest run --to codex --watch    # one runner per agent; they can run at the same time
```

The final `-` makes Codex read the mission from standard input. The runner runs each agent as itself (`COGNOIA_AGENT=codex`), so the board shows `codex` as the holder. Real test: Codex did this repository's Q-012 (a type annotation) in 0.3 min, with the tests passing. If the editor extension's `codex` is not on PATH, point the command at its binary (`~/.vscode*/extensions/openai.chatgpt-*/bin/*/codex`) or link it into `~/.local/bin`.

A rejected quest goes back to the same runner. It redoes the quest on the same branch, on top of the previous attempt, with the reviewer's note in the mission text. Each quest has its own worktree, so the runner never needs `git stash`.

Real test: Qwen Code with `qwen3.5-4b` on Ollama fixed an `add()` that subtracted in 4.9 min, the tests passed and the quest went to `review`.

Caveats:

- **The worktree isolates Git, not the machine.** With `--yolo` the agent runs commands with your permissions. Use `sandbox = true` in the runner's entry (below) or the agent's sandbox (`qwen --sandbox`, Docker) when the quest comes from someone you do not trust.
- **Never committed:** `__pycache__`, `.venv`, `node_modules` and other caches, plus `.env`, `*.pem` and `*.key`, even without a `.gitignore`.
- **More than one runner:** give each one a name (`--as local-2`) and map it to the role in `[quest_roles]` (`local-2 = "local"`).
- **More than one local model:** add one `[quest_agents]` entry per model (say `local-9b`, with `-m` pointing at the Ollama model) and post to whichever fits, comma-separated: `quest post ... --to local-27b,local-9b`. Either one may take it. With `local-9b = "local"` in `[quest_roles]`, `quest run --as local-9b --to local` also takes the `--to local` quests, running `local-9b`'s command. On a small GPU, one medium model at a time: the gain is having options, not running several at once.
- **Editor chat vs. runner:** the Codex and Qwen chats act as `codex` and `qwen` (`cognoia setup` writes `COGNOIA_AGENT`; redo the setup and restart the chat on older installs). If a `quest run --to codex` runner is running, it and the chat compete for the same quests: the claim is atomic, whoever comes first gets it.

### Delegating from Claude Code to Cline terminals (step by step)

Claude Code plans and reviews; each Cline runs in a terminal of its own and does the quests.

**1. Once per machine:** install the Cline CLI (`npm i -g cline`), set up the runners and give them the key.

```bash
cd /path/to/project
cognoia quest setup                                          # creates the runners, if there are none
cline auth --data-dir ~/.local/share/cognoia/cline-nuvem     # OpenRouter key (serves the paid and the free one)
cline auth --data-dir ~/.local/share/cognoia/cline-local --provider ollama --apikey ollama --modelid <model>
```

Then fill in `model` for `cline-nuvem` and `cline-local` in `~/.config/cognoia/config.toml` (or pass `--model` when running).

**Local model on llama.cpp (llama-server or strata), without Ollama.** Cline reaches it as `openai-compatible`. Two changes: the setup of the `cline-local` folder, with the server already running,

```bash
cline auth --data-dir ~/.local/share/cognoia/cline-local --provider openai-compatible \
  --baseurl http://127.0.0.1:8080/v1 --modelid <model> --apikey <server key>
```

and the entry in `~/.config/cognoia/config.toml`, where the `-P ollama` written by `quest setup` becomes `-P openai-compatible`:

```toml
[quest_agents.cline-local]
cmd = "cline --data-dir /home/you/.local/share/cognoia/cline-local -P openai-compatible -m {model} -y"
model = "<model>"         # the name the server lists at /v1/models
```

Keep the other lines the entry already has. llama-server must be running when there is a quest, and if you change the server's model, change `model` too.

**2. Once per project:** run `cognoia quest setup` in it. It writes the mission types (`[quest_types]`) to `.cognoia/config.toml` and the delegation rules to a block of `CLAUDE.md`. To change or add a type: `cognoia quest setup --type blender=cline-nuvem`. Set `quest_test_cmd` too.

**3. Every time you work:** open one terminal per runner you want, in the project folder. They wait for quests; `Ctrl+C` stops them.

```bash
# terminal 1: local model (code)
cognoia quest run --to cline-local --watch

# terminal 2: paid cloud (heavy tasks)
cognoia quest run --to cline-nuvem --watch

# terminal 3, optional: free models
cognoia quest run --to cline-gratis --watch

# another model, this time only
cognoia quest run --to cline-nuvem --watch --model z-ai/glm-5.3:free
```

**4. Ask in the Claude Code chat**, opened in the project (start a new conversation after `quest setup`):

> Split this task into quests and delegate them to the Cline runners.

Claude posts the quests; the matching terminal takes each within a minute. Without the chat, post them yourself:

```bash
cognoia quest post "Annotate charge()'s return" --type codigo -t billing.py -a "ruff clean"
cognoia quest post "Generate the 3D scene" --type pesada -a "the script runs without errors"
```

**5. Review and integrate.** Ask "review the submitted quests" (Claude does not watch the board by itself) or do it in the terminal:

```bash
cognoia quest board                          # what awaits review
cognoia quest show Q-007                     # result, tests and the agent's output
git diff main...quest/Q-007                  # what changed
cognoia quest approve Q-007                  # or: reject Q-007 -n "what is missing"
git merge quest/Q-007 && cognoia quest clean Q-007 --delete-branch    # merging is yours
```

The runner only commits on branch `quest/Q-NNN`; push and merge are yours. It starts from the last commit: it does not see uncommitted work (`post` and `run` warn about it).

**If something does not move**

| Symptom | What to do |
|---|---|
| the quest stays `open` | the terminal of its recipient is not running |
| `no model chosen` | fill in `model` or pass `--model` |
| `Rate limit exceeded: free-models-per-day` | the day's free quota is over; with a `fallback` the quest passes to another runner |
| `blocked` | the agent changed nothing; see `cognoia quest show` and the log in `.cognoia/worktrees/Q-NNN.log` |

**Passing on failures.** `fallback = "cline-local"` in a runner's entry sends the quest to that runner when the agent ends with an error (quota, unknown model, crash), with what was already done. A timeout does not count, and no runner gets back a quest it already failed. It is off by default. `timeout_min` in an entry gives a runner its own limit.

**Heavy tasks.** With a cloud model, only the model runs elsewhere: Blender and rendering use your computer. Set `exclusive = "gpu"` on the runner that receives them, so it does not compete for memory with the local model. In the sandbox the GPU is not visible (CPU rendering only) and programs installed in your home need to be in `read_dirs`; not tested with Blender.

### Cross review: one runner reviews the other (ADR-098)

It is optional and **off** by default: the lead (Claude Code) reviews everything the runners do. Turn it on with `quest_cross_review = true` and use `quest run --review`: a runner then also reviews what the others handed in, before taking quests of its own. Whoever posts decides who reviews: with the option on, the `reviewed_by` of the agent that did the quest; with `--complex`, the lead (`quest_lead`), or `--reviewer <name>`. Only the named reviewer, the lead or you (`human`) can decide. **Approving never merges**: `quest board` lists the approved quests not merged yet.

```toml
quest_lead = "claude-code"          # reviews the quests posted with --complex
quest_cross_review = true           # without it, the lead reviews everything

[quest_agents.cline-cloud]
cmd = "cline --data-dir /home/you/.local/share/cognoia/cline-cloud -P openrouter -m {model} -y"
model = "the OpenRouter model id you choose"
reviewed_by = "cline-local"
reviews = "any"
sandbox = true
write_dirs = ["~/.local/share/cognoia/cline-cloud"]
env = { CLINE_TRUST_WORKSPACE = "1" }

[quest_agents.cline-local]
cmd = "cline --data-dir /home/you/.local/share/cognoia/cline-local -P ollama -m {model} -y"
model = "the name in `ollama list` you choose"
context_tokens = 32768
exclusive = "gpu"
reviewed_by = "cline-cloud"
reviews = "small"                   # what it may approve, see below
sandbox = true
write_dirs = ["~/.local/share/cognoia/cline-local"]
env = { CLINE_TRUST_WORKSPACE = "1" }
```

```bash
cline auth --data-dir ~/.local/share/cognoia/cline-cloud     # the key stays only here, in Cline's config
cognoia quest run --to cline-cloud --review --watch          # one terminal each
cognoia quest run --to cline-local --review --watch          # 

cognoia quest post "..." -t src/x.py -a "..." --to cline-local              # reviewed by the other Cline
cognoia quest post "..." -t src/x.py -a "..." --to cline-cloud --complex    # reviewed by Claude
cognoia quest reviewer Q-012 claude-code                                     # change the reviewer later
```

Before asking the model, the runner runs the tests again, on a clean checkout of the submitted commit:

| Situation | What happens |
|---|---|
| tests fail | the quest goes back to its author with the output, without spending the model |
| tests already failed before, or there is no `quest_test_cmd` | it passes to the next named reviewer or to the lead |
| change beyond what the reviewer may decide | same |
| verdict missing, ambiguous, failed or timed out | stays in `review`; on the 2nd failure on one commit it passes on |

- **What a reviewer may approve.** `reviews = "small"` (the default) takes up to 5 files and 200 lines (`review_max_files`, `review_max_lines`), only inside the quest's `--target` files (required), without touching existing tests, dependencies, CI or configuration. `reviews = "any"` lifts those limits. Either way, the diff has to fit in half of `context_tokens`.
- **Instructions in the diff do not count.** The reviewer runs read-only on the commit the work started from, so rules (`.clinerules`, `AGENTS.md`) created by the branch are not loaded. The verdict carries a code drawn for each review. This lowers the risk; a small model can still judge wrongly.
- **Cline never uses Claude.** Cline's default model is a Claude one, so a `cline` command without `-P` and `-m`, with a Claude/Anthropic model or provider, or with `openrouter/auto`, is refused before claiming a quest. `{model}` in the command takes the entry's `model` or `quest run --model`.

**Sandbox (`sandbox = true`, Linux only, needs `bwrap`).** The agent writes only to the worktree and `write_dirs`. The home, other disks, `/run` (Docker) and the rest of the main checkout, with the board and `.env`, are not visible, except tool folders and `read_dirs`. Your shell's variables are not passed (use `env`, never for keys). Tests run without network. It is required for `--review` and optional otherwise. Limit: the agent needs the network to reach its model, so it can still send out what it can read, its own key included. Use a separate key with a spending limit.

Other runners, with the credentials already in their folders:

```toml
[quest_agents.codex]
cmd = "codex exec --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check -"  # the sandbox is Cognoia's
reviewed_by = "cline-cloud,cline-local"
sandbox = true
read_dirs = ["~/.codex/config.toml"]     # protects this file inside the writable folder
write_dirs = ["~/.codex"]

[quest_agents.antigravity]
# --no-server: without it, agy may use a server that runs outside the sandbox
cmd = "/home/you/.gemini/bin/agy --no-server --dangerously-skip-permissions -p {prompt}"
reviewed_by = "cline-cloud,cline-local"
sandbox = true
read_dirs = ["~/.gemini/bin", "~/.gemini/config"]
write_dirs = ["~/.gemini"]
```

## Languages

| Level | Languages |
|---|---|
| Classes, functions/methods, calls and imports | Python (and `.ipynb` notebooks), JavaScript, TypeScript/TSX, Java, Go (methods under the receiver type), Rust (`impl` methods under the type), C#, C, C++, Kotlin, Swift, Scala, PHP |
| Classes, functions and calls (no imports) | Ruby, Lua, Bash |
| Schema and documentation | SQL (tables, columns, keys), Markdown, text, RST, PDF, configs (`.toml`, `.yaml`, `.json`) |
| Basic symbols only (generic spec) | Dart, Elixir, Haskell, Zig, Julia, R and the rest of `tree-sitter-language-pack` |

The name-based guess (when the import does not say where a function comes from) only links files of the same language family, so a Ruby `parse()` does not point at a C `parse` (ADR-043).

**C and C++ in large projects** ([ADR-056](DECISIONS.md)):
- `#include "x.h"` is linked to the right file by path (relative to the file first, then the nearest one), and including `x.h` makes the `x.c` beside it reachable. Calls between files go from guesses to confirmed.
- Functions defined through a macro, such as `SYSCALL_DEFINE(openat, ...) { }` and `TEST_BEGIN(test_x) { }`, get the argument as their name. Loop macros inside functions (`for_each_cpu(...) { }`) are not symbols.
- A `static` function of a `.c` file never receives calls from another file. Among functions with the same name, the one in the nearest directory wins.
- Measured on the Linux kernel's `fs/`: confirmed calls between files went from 2 to 34,646, ambiguous ones from 2,566 to 226. What remains are real `#ifdef` variants.
- gtest-style tests, such as `TEST_F(DBTest, Empty) { }`, become `DBTest.Empty` instead of one more function called `TEST_F` ([ADR-057](DECISIONS.md)).

**JavaScript, TypeScript and TSX** ([ADR-057](DECISIONS.md)):
- Arrow functions and function expressions get the name they are bound to: `const Button = () => {}`, `export const f: Fn = (x) => x`, `obj.on = function () {}`, `{ save: () => {} }`, class fields (`handle = () => {}`), also through `memo(...)`, `forwardRef(...)`, `useCallback(...)`, `as` and `satisfies`. Loose callbacks (`xs.map(x => x.id)`) are not symbols: their calls already count for the function that contains them.
- Imports of the repository's own packages (monorepo/workspace) resolve through the `package.json` `name` (`@acme/common` → `packages/common/src/index.ts`, `@acme/common/colors` → `packages/common/src/colors.ts`), and `tsconfig.json`/`jsconfig.json` aliases (`"paths": {"@/*": ["./src/*"]}`) by path. `./util.js` inside TS code points at `util.ts`. Outside packages (`react`) give no edge, instead of a guess by the last part of the name.
- Measured on excalidraw: code files with no symbol went from 532 to 126, confirmed calls between files from 77 to 2,589, and the 3,587 guessed imports gave way to 4,103 confirmed ones.

**Rust** ([ADR-057](DECISIONS.md)):
- `use` resolves by module path: `crate::` from the crate's `src/`, `self::` and `super::` from the current module, another workspace crate's name (from its `Cargo.toml`) from that crate's `src/`, and `mod foo;` links to `foo.rs` or `foo/mod.rs`. The longest prefix that is a module file wins. `std` and outside crates give no edge.
- Items re-exported (`pub use`) by an imported `mod.rs`/`lib.rs` count as imported too.
- `Foo::new()` only links to the `new` of type `Foo` (and `Self::new()` to the type of its own `impl`); `Vec::new()` does not land on some `new` in the project. Measured on tokio: targets per call went from 2.0 to 1.34 on average.

A generated or minified file nested thousands of levels deep no longer aborts indexing: it keeps the symbols read up to that point and the rest of the project goes on.

## Memory Protocol

A memory is only useful if the next session can retrieve it and act on it. That is why Cognoia defines a canonical format for the body of every memory:

| Field | Content |
|---|---|
| **What** | what was done |
| **Why** | why it was needed |
| **Where** | where in the code (files, symbols) |
| **Learned** | the reusable lesson |
| **Rejected** | optional: the alternative that was discarded and why, so the next session does not propose it again |

The full usage contract (when to save, how to name topics, when to write a handoff) is in [src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md), installed into agents by `cognoia setup`.

### Topics (`topic_key`)

A `topic_key` is a stable key such as `architecture/auth-model` that groups a subject that evolves over time. Saving a memory with an existing key replaces the previous version instead of creating a duplicate. The two mechanisms complement each other: `topic_key` groups, `supersedes_id` versions within the group.

To avoid fragmentation (`auth`, `authentication`, `auth-module`…), use `suggest-topic` before creating a new key.

### Session handoff

`session_summary` writes an end-of-session summary with the goal, findings, completed work, next steps and relevant files. In Claude Code, the `SessionStart` hook injects the current branch's latest handoff at the start of the next session (not after a context compaction).

### Git worktrees

All worktrees of a repository use the main worktree's memories: `memory.db` and the list of approved memories (`trust.json`) live in its `.cognoia/`. A lesson saved by an agent in worktree `task-1` reaches the agent in `task-2` on its next search, with no export or import. The graph stays per worktree, since each one is on its own branch; run `cognoia init` in each worktree to get its graph.

To give a worktree its own memories, set `worktree_shared_memory = false` in its `.cognoia/config.toml`. If the main worktree never ran `cognoia init`, each worktree uses its own folder, as before.

### Who saved each memory

Each memory stores the agent that saved it: the value of `COGNOIA_AGENT` or, without it, the name the MCP client reports (`claude-code`, `qwen-code`...). The name shows up in the memory's `inspect_context`, in its history (`memory_ops action=history`) and in `cognoia memory review`. Older memories, or ones saved without either, have no author and are exported exactly as before.

To make an agent's memories wait for your approval before they reach the others, list it in `config.toml`:

```toml
review_memories_from = ["local"]   # the local quest runner, for example
```

A memory from those agents starts unverified, like one from outside this machine: it is not injected, the MCP withholds it, and it waits for `cognoia memory review` / `cognoia memory verify <id>`.

### Several agents at once

Several agents can work on the same repository at once, each with its own MCP server, in the same checkout or in worktrees. What each one saves (memories, quests, the graph of its edits) is visible to the others, and nothing is lost.

- **Edit, then see it.** Before answering, `query_brain` and `inspect_context` bring edited, uncommitted files into the graph. Refreshes from different agents go through the database write lock one at a time. An agent never writes over the graph a version older than what is on disk.
- **`pending` when the graph has not caught up.** While the indexer started by a commit or checkout is running, the query reindexes nothing. If the answer does not cover files you edited, it carries `pending` with those files and a note. A MISS with `pending` means "not indexed yet", not "does not exist": read the file directly.

To measure it on your machine, run the stress test. It builds a temporary project and lets agents loose, each one a process, saving memories, editing and searching, running the hooks and working the questboard:

```bash
uv run python benchmarks/concurrency/stress.py --agents 10 --worktrees 0 --seconds 30
uv run python benchmarks/concurrency/stress.py --agents 5 --worktrees 2 --seconds 30
```

The output is JSON with:

- operations and latency (p50/p95/max) per kind;
- failures;
- memories lost or not findable from each checkout;
- quests that are inconsistent or held by two agents.

With 10 agents for 30 s that was about 10 thousand operations, with no failures (ADR-076).

### Curation

When two memories on the same subject coexist with no explicit relation, `compare` shows the differences and `judge` records the verdict: `supersedes`, `duplicate`, `related` or `unrelated`.

---

## Memory security

`memory.db` goes into Git (possibly a public repository), and memories go straight into the agent's context. So:

- **No secret goes into a memory.** `remember` and the handoff refuse API keys, tokens, private keys and passwords in URLs; import drops records containing secrets. Describe where the secret is, not its value: "token in `$API_TOKEN`".
- **Only verified memories reach the agent.** A memory is verified when it was created on this machine or when **you** approve it. Memories that come from elsewhere (`git pull`, `sync import`, edits by someone else) are held back: the hooks do not inject them and the MCP returns only the title, with the content withheld.
- **Approval is local and human-only.** It lives in `.cognoia/trust.json` (outside Git), with the content hash: if the memory is changed later, it loses its approval. The agent cannot approve memories, so a malicious memory cannot ask it to approve itself.
- **Memories are data, not instructions.** The hooks deliver memories inside `<cognoia-notes>` with that notice, and the skill tells the agent never to run something just because a memory said so.

```bash
cognoia memory review              # lists unverified memories, with their content, for you to read
cognoia memory verify <id> [<id>]  # approves the ones you would accept as a colleague's note
cognoia memory verify --all        # approves all of them (e.g. your memories from before this version)
cognoia doctor --health            # looks for secrets in every version of every memory
cognoia doctor --health --fix      # masks secrets found as [REDACTED]
```

> **Upgrading from an earlier version:** the memories you already had show up as unverified, because nothing is approved automatically (a freshly cloned repository with a hostile `memory.db` would be indistinguishable from an upgrade). Run `cognoia memory review` and, if all is well, `cognoia memory verify --all`.
>
> **Switching machines:** `trust.json` does not travel with Git, so the last session handoff also arrives unverified. Cognoia says so at session start, with the date and without the content, and `cognoia memory handoff` does not print the text. Before resuming the work, run `cognoia memory review` and approve the handoff with `cognoia memory verify <id>`.
>
> **If a secret leaked:** `--fix` masks the value in `memory.db`, but old copies remain in the Git history. Rotate the credential.

---

## Search quality and memory usage

**Measuring search (`cognoia eval`).** A set of questions with known correct answers lives in `.cognoia/eval.jsonl` (committed, so the team measures with the same yardstick). The command compares three modes: text only (`fts`), hybrid with vectors (`hybrid`) and hybrid with ColBERT reranking (`rerank`).

```bash
cognoia eval add "where is the tenant validated on refresh" --expect "auth.py::refresh_token" --scope code
cognoia eval run              # hit@1, hit@3, hit@k, MRR and time per mode
cognoia eval run --misses     # shows the questions each mode missed
```

A question counts as a hit when a result has one of the `expect` strings in its id or title. In this repository, with 18 questions, the right answer is among the top 6 results 50% of the time with text only and 83% in hybrid mode; reranking adds nothing. This measurement is what showed that documentation sections (in Portuguese, like the questions) pushed code down the ranking, and led to the ordering fix that raised hybrid from 61% to 83%.

**Generating questions automatically (`cognoia eval generate`).** With 20 or 30 hand-written questions, a 5-point gap between two modes can be chance. The command samples the project's functions, methods and classes (outside tests, examples and benchmarks, at least 4 lines long) and active memories, and asks a local LLM, through [Ollama](https://ollama.com), for the question someone would ask to find each one without knowing its name. Nothing leaves the machine.

```bash
ollama pull qwen3.5:4b                       # once; about 3 GB
cognoia eval generate                        # 60 code + 20 memory questions in .cognoia/eval.generated.jsonl
cognoia eval generate -n 100 -m 25 --lang en # other amounts, questions in English
cognoia eval generate --append               # adds new targets, without repeating those in the file
cognoia eval run -f .cognoia/eval.generated.jsonl --misses
```

- **Why an LLM, not the docstring:** the text index holds each symbol's body, docstring included. A question copied from the docstring would favour text search unfairly.
- **Leak filter:** the prompt forbids code names, and Cognoia drops any question that still names the symbol, the file or a code-shaped word from the snippet (`snake_case`, `camelCase`); for memories, the title or code words from the body. Model calls are capped (3× the request).
- **Reproducible:** the same `--seed`, model and index give the same targets and questions (temperature 0). Each line records the model in `"source"`.
- **Options:** `--code/-n`, `--memories/-m`, `--model` (default `qwen3.5:4b`, about 2 s per question on the CPU), `--lang pt|en`, `--seed`, `--out/-o`, `--append`. The Ollama address comes from `OLLAMA_HOST` (default `http://localhost:11434`).
- **Measured on this repository (127 generated questions, top 6):** memories 25 of 27; code 22 of 100 in hybrid and 8 of 100 with text only. For code questions, documentation sections take on average 3.5 of the first 6 places; without them, code hits double (44 of 100). Generated questions are vaguer than hand-written ones (some describe a small detail), so the absolute number is low, but it works for comparing modes and models.
- **Cap on documentation at the top ([ADR-066](DECISIONS.md)), measured with this set:** in a code search (`scope="code"`, `cognoia query --scope code`), documentation sections, whole files and tests only come after the symbols, filling the slots left over. In the general search (`scope="all"`, the default), at most one of them stays ahead of the symbols, because sometimes the answer is a README section ("how do I remove cognoia from a project"). Top-6 result: generated code questions from 19% to 72% (first place, 10% to 29%); hand-written set from 77% to 91% (first place, 59% to 73%); memories unchanged (25 of 27).

**Memory usage (`cognoia memory usage`).** Cognoia records, on this machine only (in `structure.db`, outside Git), when each memory reaches the agent (session start, prompt recall, `query_brain`, `inspect_context`) and explicit feedback (`confirm`, `supersede`, `judge`, `verify`). The command shows how many times each memory was used and which never were. This data will guide a future importance and archiving step; for now nothing is archived automatically.

**Measuring with real sessions (`benchmarks/agentic/`).** `cognoia eval` measures whether search finds the answer, not how much the agent spends. The benchmark runs real Claude Code sessions (`claude -p`) with and without Cognoia on the same tasks and compares **tokens per correct answer**: the total spent (including failed runs) divided by the number of correct answers. It also compares cost, tool calls and time.

```bash
# tasks.toml: 12 tasks on two projects other than Cognoia (Rumen and previdIA_MBA@correicional);
# the file header has the clone commands and the pinned commits
python benchmarks/agentic/run.py validate benchmarks/agentic/tasks.toml   # no API: does the check tell the right answer from a plausible wrong one?
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --arm baseline --arm cognoia --reps 5 --model sonnet --max-usd 1
python benchmarks/agentic/run.py run ... --arm cognoia2=/path/venv/bin   # compares a candidate version
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --resume benchmarks/agentic/runs/<date> --only rumen- --max-sessions 10   # continues in parts
```

Each task comes with a sample right answer and a plausible wrong one; `validate` rejects the task if the check cannot tell them apart, and `run` does not start while any task is invalid. For modification tasks, use `check_cmd` (a hidden test that runs after the session) and `solution_cmd` (a reference fix): `validate` confirms the check fails on the untouched repository and passes after the fix. Both commands receive `$BENCH_DIR`, so check scripts and reference fixes live in `benchmarks/agentic/checks/` and `solutions/`, outside the folder the agent sees. To recall a decision saved in another session, use `setup_prompt`.

Each run works on a fresh copy of the repository, with a single-commit Git history, in `<tmp>/cognoia-bench`. `run` refuses a folder that sits inside another project with a `CLAUDE.md` or `AGENTS.md`, because Claude Code reads those files from parent folders and they would leak into both arms. Only project settings are loaded (`--setting-sources project`, no user settings or plugins), and only the tested arm's MCP (`--strict-mcp-config`). Auto memory is off and the session is not saved. The user's `CLAUDE.md` can still be read (in the arms without Cognoia the `cognoia` command is hidden, so that file cannot send them to it); for full isolation use `--bare` (requires `ANTHROPIC_API_KEY`), but then hooks do not run. Indexing happens once per repository and arm, outside the measurement. In standard mode (with vectors) it takes minutes; `--init-arg=--no-vec` speeds it up. The summary goes to `runs/<date>/summary.md`; raw results stay on the machine (`.gitignore`). **Every run spends API credit or the plan's usage limit:** start with `--reps 1 --only <id>`. When logged in with a Pro plan (without `--bare`), each session's result is saved right away; if the limit runs out, `run` stops without recording the incomplete session and prints the `--resume` command to continue.

### Benchmark results

Run `20261209-084126`: Claude Sonnet, 5 repetitions per task and arm, tokens including cache reads. "Correct" = correct answers; "tokens/correct" = everything spent divided by the correct answers.

| Task | Kind | Without Cognoia | With Cognoia |
|---|---|---|---|
| Rumen: where a damaged PDF is repaired | locate | 5/5 · 109k | 5/5 · 135k |
| Rumen: maximum pause after an LLM quota error | flow | **2/5** · 446k | **5/5** · 167k |
| Rumen: who calls `abrir_pdfplumber` | callers | 5/5 · 108k | 5/5 · 111k |
| Rumen: change the default overlap across the project | modify | 5/5 · 136k | 5/5 · 165k |
| Rumen: why PyMuPDF and not pikepdf (decision from another session) | memory | **0/5** | **5/5** · 358k |
| previdIA: where revoked text is discarded | locate | 5/5 · 165k | 5/5 · 195k |
| previdIA: API request limits | flow | 5/5 · 116k | 5/5 · 143k |
| previdIA: when the RAG abstains | flow | 5/5 · 150k | 5/5 · 152k |
| previdIA: lower the API headroom to 80% (with tests) | modify | 5/5 · 230k | 5/5 · 307k |
| previdIA: why 90% of the limit (decision from another session) | memory | 5/5 · 326k | 5/5 · 310k |
| Rumen: pass the PDF password through the whole call chain | build | **4/5** · 684k | **1/5** · 3.36M |
| Rumen: table OCR DPI through every layer | build | 5/5 · 240k | 5/5 · 269k |
| **Total** | | **51/60 · 262k** | **56/60 · 266k** |

What the numbers say:

- **Overall, Cognoia got more answers right but did not save tokens:** the cost per correct answer was a tie. Until 2026-12-28 this table left out the two build tasks of the same run and showed a saving (224k versus 204k) that does not hold once they are included.
- **The password task is inconclusive.** Repeated with a corrected check (run `20261212-094928`), it flipped: 2/5 · 1.26M without Cognoia and 4/5 · 714k with it. With 5 repetitions, neither difference is significant.
- **Cognoia wins when the answer spans several functions** (the pause after a quota error is decided in a different function from the one that handles the error) **and when it depends on a decision from another session**. In previdIA the session without Cognoia also got the memory question right, because it had written the decision into the project's own `docs/DECISOES.md`; the advantage shows in projects without a decision log.
- **For lookups of an obvious name or a literal value, grep is enough**, and in this run Cognoia cost 2% to 33% more, besides being slower (17 s versus 10 s per session on average).
- About 36k tokens per turn are Claude Code's own prompt and tools, the same in both arms; Cognoia saves mainly when it avoids turns.
- The first run (`20261209-081120`) is invalid: the copies sat inside the Cognoia folder and inherited its `CLAUDE.md`. That run revealed that memories without an anchor had no way to have their full text read, which `inspect_context(<memory id>)` fixed.

**After that run.** These measurements cover only the Cognoia arm, in separate runs, so they are an indication and not a direct comparison:

| Change | Task | Before | After |
|---|---|---|---|
| `query_brain` and `inspect_context` loaded from the start (run `20261212-100309`, 5 repetitions) | locate (Rumen) | 135k | 113k |
| | callers (Rumen) | 111k | 97k |
| | modify (Rumen) | 165k | 159k |
| | API limits (previdIA) | 143k | 100k |
| `inspect_context` shows callers that have many links, [ADR-086](DECISIONS.md) (run `20261221-082337`, 3 repetitions) | callers (Cognoia) | 178k | 76k |

### Battery of 2026-12-29

Runs `20261229-063328` (Rumen) and `20261229-063831` (previdIA): Claude Sonnet 5.6, medium effort, 10 repetitions per task and arm. The table holds 11 of the 12 tasks; the other one, a Rumen memory task, is right below.

| Kind (tasks) | Without Cognoia | With Cognoia | Tokens/correct | Cost/correct | Time per session |
|---|---|---|---|---|---|
| locate (2) | 20/20 | 20/20 | 0% | −13% | 9 s → 16 s |
| flow (4) | 40/40 | 40/40 | −6% | −6% | 8 s → 12 s |
| modify (2) | 20/20 | 20/20 | +2% | −11% | 18 s → 36 s |
| build (2) | 19/20 | 20/20 | +2% | −15% | 75 s → 84 s |
| memory (1) | 10/10 | 10/10 | +13% | +23% | 6 s → 26 s |
| **Total (11)** | **109/110 · 246k** | **110/110 · 252k** | **+3%** | **−10%** | **22 s → 31 s** |

- **Under the plan's rule (15% in tokens or 20 points in correct answers), every kind is inconclusive.** Cognoia did not save tokens overall, was 10% cheaper and was slower.
- **The advantage on flow questions from the 12-09 run did not reproduce:** the arm without Cognoia got 40 of 40.

**Rumen memory task (PyMuPDF), run again in isolation:** 8/10 without Cognoia and 10/10 with it. In the first attempts the arm without Cognoia reached the `cognoia` command and a note that an earlier run had left in the project's real memory; both were removed. Without them, the agent created a `CLAUDE.md` by itself to keep the decision. Tokens do not compare on this task: the control arm spends them looking for the command that the user's `CLAUDE.md` says to use. The 0/5 of the 12-09 run, on the same question, probably came from the same leak (the decision was saved outside the copy) and should not be quoted.

**Resuming interrupted work** (pilot, run `20261229-063911`): session 2 continues what session 1 started, under a rule said only in the conversation. Code only: 1/5 (plus one timeout). With a `NOTAS.md`: 6/6, 787k tokens per correct answer. With Cognoia: 6/6, 657k. These are 2 scenarios: they validate the test and decide nothing.

**Many accumulated decisions** (runs `20261229-145330` and `20261229-145333`): a new session must find, among 200 decisions, the rule that applies to the task, which replaced an older one. Both arms get the same texts; 10 repetitions on 2 scenarios.

| | Correct | Tokens/correct | Cost/correct | Time |
|---|---|---|---|---|
| `NOTAS.md` (32 KB) | 20/20 | 470k | US$ 0.26 | 45 s |
| Cognoia | 20/20 | 321k (−32%) | US$ 0.16 (−36%) | 51 s |

It passes the criterion written beforehand (same accuracy, at least 15% fewer tokens). Caveats: there are only 2 scenarios; the 200 decisions are generated from a text template; the agent read the whole `NOTAS.md`, and a file organised by subject may narrow the gap. The advantage depends on how large the notes are.

### When it is worth it

What the evidence supports today:

| Situation | Worth it? |
|---|---|
| Decisions from other sessions, in a project with no decision log | Little difference when the agent may create a file: 8/10 versus 10/10, on one question |
| Decisions from other sessions, in a project that already logs them | Tie |
| An answer that spans several functions | Tie on correct answers in the 12-29 battery (40/40 in both) |
| An obvious name or a literal value | No: grep is enough |
| Large changes across many files | Tie (19/20 versus 20/20, same tokens) |
| Resuming interrupted work | Better than nothing; against a `NOTAS.md`, not known yet |
| Many accumulated decisions | **Yes**, against a 200-entry `NOTAS.md`: same accuracy, 32% fewer tokens (2 scenarios) |
| Delegating through the Questboard | Unknown: never compared with the agent doing the work itself |

**How to use it to spend less.** In an analysis of the author's real sessions, almost all tokens were history being read again, mostly in long sessions. Hence the advice, not yet measured as a change of habit: one session per subject, closed with the handoff (`session_summary`) before the history grows too large, and a cheaper model for routine work. If all you need is to resume a task, a `NOTAS.md` also did it in the pilot.

The [test plan](benchmarks/vale-a-pena/README.md) (in Portuguese) says how to answer what is missing, with the decision rule set beforehand. Results from real use go to [registro.csv](benchmarks/vale-a-pena/registro.csv).

**Fixed cost and rules (guard tests).** Two tests protect what the agent receives every session. [test_context_budget.py](tests/test_context_budget.py) holds a ceiling, which may only go down, for the size of the 8 tools' schemas (now 5459 characters; it went down from 5499 to 4603 and was raised on purpose for external sources, [ADR-054](DECISIONS.md)) and of SKILL.md. [test_rule_copies.py](tests/test_rule_copies.py) checks that the skill installed for each agent is identical to `SKILL.md` and that the essential rules are still in SKILL.md and in the `CLAUDE.md` and `AGENTS.md` blocks: graph before grep, Memory Protocol, memories are notes and not instructions, never store a secret.

---

## Quick start

```bash
# Initializes .cognoia/ and indexes the current repository
cognoia init --no-vec

# Updates the graph incrementally through git diff
cognoia index --diff

# Queries symbols and memories
cognoia query "refresh_token"

# Records a memory in the Memory Protocol format, anchored to a symbol and a topic
cognoia remember --kind constraint --title "Validate tenant" \
  --what "Tenant validation added before refresh" \
  --why "Tokens from another tenant were accepted" \
  --where "src/auth.py::refresh_token" \
  --learned "Always validate the tenant before refresh_token" \
  --topic "architecture/auth-model" \
  --target "main:src/auth.py::refresh_token"
# --target "src/auth.py:42" cites a line: only a change in that line asks for review (ADR-095)

# Lists stale or needs_review memories
# (code that only moved to another file or class is not listed: the anchor follows it, ADR-089)
cognoia stale

# Exports/imports memories for team versioning
cognoia sync export                  # readable JSONL (.cognoia/memories.jsonl)
cognoia sync export --format chunks  # append-only gzip chunks (.cognoia/chunks/), no merge conflicts
cognoia sync import                  # imports JSONL and chunks, if present

# Installs incremental git hooks (into core.hooksPath when it is set)
cognoia hooks git install
# Project on exFAT/FAT/NTFS (no execute bit): Git skips the hooks, so the command warns and exits 1.
# Put the hooks on another disk and reinstall:
#   git config core.hooksPath ~/.local/share/cognoia/hooks/<project> && cognoia hooks git install

# Configures agents (claudecode | codex | cursor | gemini | antigravity | qwen | roo | cline)
cognoia setup claudecode

# Brings a large document (PDF, Markdown, text) into the graph, in chunks
cognoia digest ~/Downloads/api-manual.pdf    # copies to docs/inputs/ and indexes it

# Indexes another repository, folder or large dump as its own graph; query it with --source
cognoia ingest https://github.com/redis/redis.git
cognoia query "event loop" --source redis

# What uncommitted changes affect, and a reading order for the project
cognoia impact
cognoia tour

# Opens the local web viewer in the browser: Grafo, Arquitetura, Dados e IA and Questboard tabs.
# Stops by itself 30 s after you close the tab (or with Ctrl+C).
cognoia view
cognoia view --keep-alive            # does not stop when the tab closes
cognoia view --export graph.html     # exports static HTML (or .svg), no server

# Removes Cognoia from the project (backs up the memories first)
cognoia uninstall
```

### Curation and handoff from the CLI

```bash
cognoia memory topics                                # lists existing topics
cognoia memory suggest-topic "auth model" -k decision
cognoia memory compare <id_a> <id_b>
cognoia memory judge <winner> <loser> --verdict supersedes
cognoia memory handoff --goal "Migrate auth" --done "..." --next "..." --file src/auth.py
cognoia memory handoff                               # shows the latest handoff
cognoia memory review                                # unverified memories
cognoia memory verify <id> | --all                   # approves memories (you only)
cognoia memory usage                                 # how many times each memory reached the agent
```

### Diagnostics (`cognoia doctor`)

```bash
cognoia doctor            # graph diagnostics (cycles, hubs, unused code) + operational health
cognoia doctor --health   # operational health only
cognoia doctor --fix      # applies safe repairs
```

The health check covers SQLite integrity, schema migration (useful after a `git pull`), FTS5 index drift, graphs of deleted branches, secrets in memories, unverified memories, orphaned memories and links, and topics with conflicting versions. `--fix` rebuilds FTS, removes graphs of deleted branches, masks secrets and fixes anchors coming from other branches.

**Unused code:** the diagnostics list functions and classes that nothing in the project seems to use, on the current branch only. It is a list of candidates to review; nothing is deleted. To avoid false alarms, it leaves out tests, decorated symbols (commands, routes, fixtures), special methods (`__init__`...), methods that override a library (`do_GET`) and any name mentioned elsewhere in the code (callbacks, `__all__`, type annotations). The list also appears under "Code health" in the viewer and in `graph_overview(mode="diagnostics")` over MCP.

### Architecture (`cognoia diagram` and the Architecture tab)

A simple map of the project, built from the graph with no LLM and no tokens spent: folders in layers (users above what they use), files inside them and the links between folders, counting calls, imports and table uses. In the viewer it is the **Arquitetura** tab: hover a box to see that file's links, and click "Abrir no grafo" to see its symbols.

**Moving around the diagram:**

- **Enter a folder:** double-click the box (or the group), or the "Entrar na pasta" (enter folder) button in the side panel. The path at the top goes back to any level, and Backspace goes up one. The location is kept in the link (`#arquitetura:src/app`), so you can share or reload it.
- **Links outside the folder:** inside a folder, each box shows ↗ (links that leave the folder) and ↙ (links that come from outside).
- **Click an arrow** to list the calls, imports and inheritances behind it, with source function, target and line (up to 300). Click one to open it in the graph. Inferred links (INFERRED) only show with that option on.
- **Impact of changes:** in the side panel section, click **Pintar** (paint) to color the diagram with what the uncommitted changes affect (the same as `cognoia impact`): red for changed files, strong orange for files that use something changed directly and light orange for files affected further away. The field starts as `HEAD`; change it to another ref (`main`, `HEAD~3`) to compare against it. **Limpar** (clear) goes back to normal.

The exported HTML (`cognoia view --export`) keeps the diagram but cannot enter folders, list calls or paint impact, which need the server.

```bash
cognoia diagram                    # layers, folders, links and what to review (text)
cognoia diagram --mermaid          # Mermaid flowchart: one box per folder (--files: every file and link)
cognoia diagram -o ARCHITECTURE.md # page with the drawing, how to read it and a table of the folders; GitHub draws it
cognoia diagram --json --tests     # everything, test files included
```

The flowchart by folder is meant for someone who does not know the project: each box says what the folder is for (from its docstring), its size and its role (by color). Only the arrows that tell the structure are drawn: a direct link is left out when the other arrows already lead there, unless it is the main one of its box. The page says how many were left out. Dashed red with ↑ is the box below using the box above, which closes a cycle. When `origin` is on GitHub, clicking a box opens its folder ([ADR-093](DECISIONS.md)).

**What to review:** cycles between files (with the weakest link, the best one to cut), stable modules that depend on unstable ones (instability = uses / (uses + used by)), large central modules, and the most used ones. To check layers, list them top-down in `.cognoia/config.toml` (patterns as in `.gitignore`); a lower layer using an upper one shows in orange:

```toml
layers = [
  ["src/app/cli.py", "src/app/api/"],
  ["src/app/services/"],
  ["src/app/storage/"],
]
```

Agents get the same summary with `graph_overview(mode="architecture")`.

**Roles ([ADR-060](DECISIONS.md)):** every file and folder gets a role inferred from its path alone, with no LLM: **UI** (`components/`, `pages/`, `.tsx`, `.vue`, `.css`...), **command line** (`cli.py`, `cmd/`, `main.go`, `__main__.py`), **API / routes** (`api/`, `routes/`, `controllers/`, `handlers/`), **data** (`models/`, `db/`, `storage/`, `migrations/`, `.sql`, `.prisma`), **utility** (`utils/`, `helpers/`), **configuration** (`config/`, `settings.py`), **test**, and **core** (everything else). In the Arquitetura tab each box shows its role in the corner, and the **Papéis** section of the sidebar highlights every file of a role with one click. The `graph_overview(mode="architecture")` summary lists files by role.

Roles only describe; they raise no warnings. We tried flagging "a lower layer using an upper one" from roles, and on real projects nearly every hit was a normal pattern (excalidraw: 20 warnings, tokio: 23, leveldb: 8, such as actions using components). To check layers, use `layers` in `config.toml`, above.

Tests are recognized by folder (`tests/`, `test/`, `__tests__/`) and by name (`test_*.py`, `*_test.go`, `*.test.ts`, `*.spec.ts`, `conftest.py`). This applies to diagnostics, roles, impact and the tour.

### Data and AI (`cognoia diagram --data` and the Data and AI tab)

Where the project stores data and where it uses AI, found in the code text without running anything:

- **Tables:** created in `.sql` files, inside strings in code (`CREATE TABLE`) or by an ORM (`__tablename__`). For each one, which functions read it (`SELECT … FROM`, `JOIN`) and which write it (`INSERT`, `UPDATE`, `DELETE`).
- **Text and vector indexes:** `fts5`, `vec0` (sqlite-vec), pgvector (`vector(N)`), Chroma, Qdrant, LanceDB, Pinecone and FAISS, with the dimension when it is written out.
- **AI models:** named in code or configuration, classified as chat, embedding or rerank, with the provider.
- **AI and database libraries:** found from imports.
- **Data paths:** model → function → index, for example `BAAI/bge-m3 → index_repository → vec_dense (write)`. These are not warnings: a path is where a model and an index meet. The function (or one it calls, up to two levels down) uses the model and reads or writes the index. That shows both live in the same code, not that data passes from one to the other. In Cognoia itself, `index_repository` reads text from `search_fts` and writes the BGE-M3 vector to `vec_dense`, a real path. In `search`, though, lexical search (`search_fts`) and vector search are parallel channels that only meet in the final ranking.

In the viewer, the **Dados e IA** tab has three columns: models and libraries, files, and storage. Hover to see the links, and click to see what creates, writes and reads, with "Abrir no grafo" (open in graph).

```bash
cognoia diagram --data             # tables, indexes, models, libraries and paths (text)
cognoia diagram --data --mermaid   # Mermaid flowchart
cognoia diagram --data -o DATA.md  # Mermaid in a fenced block
cognoia diagram --data --json      # everything
```

Agents get the summary with `graph_overview(mode="data")`. **Not visible:** names built at runtime, dynamic SQL, and what is sent to external APIs.

### Questboard in the viewer (Questboard tab)

The **Questboard** tab of `cognoia view` shows the quest board:

- **Columns by status:** open, running, in review, blocked, done (and cancelled, if ticked).
- **Rows by area:** the area comes from the quest's target files, by the same role rules as the Arquitetura tab (interface, command line, API / routes, core, data, utility, configuration, test). `.md`, `.rst`, `.txt` and `.adoc` count as documentation, targets in more than one area make it integration, and a quest with no target goes under general. Untick "Separar por área" to see only the columns.
- **Cards:** id, title, area, high priority, who holds the quest and the model. Running quests pulse and say how long ago they started. The model comes from the runner's note. For quests older than that note, the model the config gives that agent today appears in italics.
- **Available agents:** the list shows even before the first quest. It includes the config's runners (`local` from `quest_agent_cmd` and each `[quest_agents.<name>]`), the chat agents set up with `cognoia setup` (Claude Code, Codex, Qwen, Roo, Cline...) and anyone who has held a quest without being in either. Each one shows its kind (runner and/or chat), model, what it is doing now, how many it has done and how many are queued for it (by name or by its role in `[quest_roles]`). **Hover** to see a balloon with the program, command, model, context window, role, how to delegate (`quest post --to <name>`, `quest run --to <name> --watch` or through the chat) and the last action.
- **Side panel:** the count per area and the history of the last 60 events (who posted, claimed, submitted, approved, sent back).
- **Click a card:** mission, acceptance criteria, targets, branch, result (diffstat, tests, the agent's summary) and the quest's timeline.

The tab refreshes itself every 10 s while it is open. Open it directly with `cognoia view` and `#questboard` in the address. It needs the server: the exported HTML does not include the board.

### Change impact (`cognoia impact` and in the viewer)

Before a commit: what your changes may break ([ADR-059](DECISIONS.md)). Cognoia compares the current code with a commit (default `HEAD`), including new files not yet added to git, and:

1. finds the symbols whose lines changed (**changed**);
2. walks the graph backwards (calls, imports, inheritance, implementation, references and table reads) and lists who depends on them, up to 3 steps away (**impacted**), with the edge it came through;
3. marks which impacted symbols are tests: those are the tests to run.

```bash
cognoia impact                 # uncommitted changes against HEAD
cognoia impact --base main     # everything the branch changed since main
cognoia impact --depth 1       # direct users only
cognoia impact --json          # for scripts
```

In the viewer, the **Impacto das mudanças** section of the Grafo tab does the same: type the base, click **Calcular**, and the graph turns red (changed) and amber (impacted, fainter the farther away); the rest fades. Agents get the list with `graph_overview(mode="impact")`.

**Limits:** the graph is the one from the last `cognoia index`, so run it if you changed many files (files the index does not know yet show up as "unindexed"). Edges inferred from names count too, so there can be some false positives. Dynamic calls (by string, reflection, injection) do not show up.

### What the change made worse (`cognoia check`)

`impact` shows who may break; `check` shows what the change made worse in the architecture ([ADR-092](DECISIONS.md)): new cycles between files and new violations of the layers set in `layers` in `config.toml`. Problems the base already had are not listed; `cognoia diagram` shows them all.

```bash
cognoia check                  # uncommitted changes against HEAD
cognoia check --base main      # everything the branch changed since main
cognoia check --strict         # exits with 1 if something got worse (for CI)
cognoia check --json           # for scripts
```

The same warning shows up by itself when a Questboard mission is submitted, for the reviewer, and in the message after an edit. It never blocks the submission. Without `layers`, only cycles are checked, and the output says so.

### Guided tour (`cognoia tour` and in the viewer)

A reading order for someone new to the project: up to 12 symbols, in order, each with the reason it was picked ([ADR-061](DECISIONS.md)). It comes from the graph alone, with no LLM, and is always the same for the same code.

- **Entry points:** nothing in the project calls them, and they reach much of the code (`main`, commands, routes). They come first.
- **Group centers:** in each large community of the graph, the symbol that ties it together the most.
- **Tables** and **most used symbols**.
- At most one step per file. The order follows the calls from the entry points.
- Tests, examples, benchmarks, demos and third-party code (`vendor/`, `deps/`, `third_party/`, `node_modules/`) are left out.

```bash
cognoia tour                   # 12 steps, with reason and file summary
cognoia tour -n 20             # more steps (3 to 30)
cognoia tour --source redis    # tour of an external source
cognoia tour --json
```

In the viewer, the **Tour guiado** section of the Grafo tab has **Começar o tour** and Previous / Next buttons; each step moves the graph to the symbol. Agents get the tour with `graph_overview(mode="tour")`.

**Limits:** the tour depends on the graph's edges. In languages where Cognoia resolves fewer calls (Rust, for example), centers and hubs are less accurate.

### Viewer search

The search box of the Grafo tab is fuzzy: several words must all match (`git ctx`), and each may match the whole name, its start, the start of a part (`camelCase`, `snake_case`), its middle, its initials (`ggc` → `get_git_context`) or letters with gaps (`idxrepo` → `index_repository`). Names weigh more than paths, and paths more than bodies. Enter goes to the first result.

### Large projects: Arquitetura tab

The browser graph shows at most 3,000 symbols. For larger projects, start from the **Arquitetura** tab ([ADR-065](DECISIONS.md)), which opens by itself when the graph would be cut:

- Above 80 files, each box is a folder (marked with ▸). **Double-click** a folder, or "Entrar na pasta" (enter folder), to see what is inside it, down to the files.
- Inside a folder, each box shows how many links leave the folder (↗) and how many come from outside it (↙).
- **Click an arrow** to list the calls behind it, and click a call to open the function in the graph.
- "Abrir no grafo" (open in graph) loads only that folder or file into the detailed graph. Above 50,000 symbols the graph only opens per folder.

On the Linux kernel's `fs/` (47k symbols), the root (75 folders) takes 0.9 s, entering a folder 0.3 to 0.4 s, and listing the 141 calls behind one arrow 0.01 s.

The Diagnóstico, Arquitetura and Dados tabs were also tuned for large projects: on the same `fs/`, diagnostics take 15 s the first time (more than 10 minutes before) and are cached until the code or the memories change.

### Command reference

Every command accepts `--path`/`-p` (repository root, default `.`) and `--help`.

| Command | What it does | Options |
|---|---|---|
| `cognoia init` | sets up the project (or updates an old setup) and indexes it | `--mode standard\|light\|team`, `--no-vec` (FTS5 only), `--dim N` (vector size, default 1024), `--agent <agent>\|none`, `--git-hooks/--no-git-hooks` (default: install) |
| `cognoia upgrade` | updates the command, then every project on the machine | `--source auto\|local\|github`, `--url`, `--tool/--no-tool`, `--projects/--no-projects`, `--scan <folder>`, `--project/-p <project>` (repeatable), `--yes/-y`, `--dry-run` |
| `cognoia index` | updates the graph from `git diff` | `--full` (rebuild from scratch), `--no-diff` (scan everything instead of using `git diff`), `--no-vec` |
| `cognoia query "<text>"` | searches symbols and memories | `--scope all\|code\|memory`, `--limit/-n N`, `--rerank` (ColBERT on ambiguous cases), `--no-vec`, `--source/-s <source>` |
| `cognoia digest <files>` | indexes large documents in chunks | `--copy-to <folder>` (for files from outside the repository, default `docs/inputs`) |
| `cognoia remember` | saves a memory | `--title`, `--kind`, `--what`, `--why`, `--where`, `--learned`, `--rejected`, `--body/-b`, `--topic`, `--target`, `--relation/-r ABOUT\|FIXED_IN\|CONSTRAINS\|OBSERVED_IN`, `--scope/-s symbol\|module\|global`, `--supersedes <id>` |
| `cognoia stale` | lists `stale` and `needs_review` memories | `--confirm <id>` (revalidate), `--supersede <id>` |
| `cognoia stats` | graph size, hubs, memories and tokens saved | `--json`, `--source/-s <source>` |
| `cognoia ingest <origin>` | indexes another repository, folder, gitingest dump or large file as an external source (graph + FTS) | `--name/-n`, `--vec <folder>` (repeatable; `.` = all), `--full` |
| `cognoia sources list` / `update <name>` / `vec <name> [folder]` / `remove <name>` | manages external sources | `update`: `--full` |
| `cognoia doctor` | graph diagnostics and database health | `--health`, `--fix`, `--top/-n N`, `--include-inferred` (cycles through guessed links), `--json` |
| `cognoia diagram` | architecture, or data and AI with `--data` | `--data`, `--mermaid`, `--json`, `--files`, `--tests`, `--output/-o <file>`, `--source/-s <source>` |
| `cognoia impact` | symbols changed since a commit and who depends on them, with the tests to run | `--base/-b <commit>` (default `HEAD`), `--depth/-d N` (1 to 6, default 3), `--json` |
| `cognoia check` | what your changes made worse: new cycles between files and new layer violations | `--base/-b <commit>` (default `HEAD`), `--strict` (exits with 1 if worse), `--json` |
| `cognoia tour` | reading order: entry points, group centers and most used symbols, with the reason | `--limit/-n N` (3 to 30, default 12), `--json`, `--source/-s <source>` |
| `cognoia view` | browser viewer: Grafo, Arquitetura, Dados e IA and Questboard tabs | `--port N` (default 8765), `--no-open`, `--keep-alive`, `--export <file.html\|.svg>`, `--source/-s <source>` |
| `cognoia setup <agent>` | installs skill, MCP and hooks | `claudecode`, `codex`, `cursor`, `gemini`, `antigravity`, `qwen`, `roo`, `cline`, `continue` |
| `cognoia hooks git install` / `uninstall` | `post-commit`, `post-checkout` and `post-merge` git hooks that keep the index fresh | |
| `cognoia sync export` / `import` | memories as JSONL or chunks for Git | `--file/-f`, `--format jsonl\|chunks` |
| `cognoia memory topics` / `suggest-topic` / `compare` / `judge` | topic and version curation | `suggest-topic`: `--kind`, `--target`; `judge`: `--verdict`, `--topic` |
| `cognoia memory handoff` | shows or stores the session handoff | `--goal`, `--discovery`, `--done`, `--next`, `--file` |
| `cognoia memory review` / `verify` / `usage` | unverified memories, approval and usage | `verify`: `<ids>` or `--all`; `usage`: `--json` |
| `cognoia eval add` / `run` | measures search quality | `add`: `--expect/-e`, `--scope`, `--file/-f`; `run`: `--modes fts,hybrid,rerank`, `--limit/-k N`, `--misses`, `--json`, `--file/-f` |
| `cognoia eval generate` | writes eval questions with a local LLM (Ollama) | `--code/-n N`, `--memories/-m N`, `--model`, `--lang pt\|en`, `--seed`, `--out/-o`, `--append` |
| `cognoia quest post` / `board` / `show` / `claim` / `submit` / `approve` / `reject` / `release` / `block` / `reopen` / `cancel` / `note` / `reviewer` / `setup` / `stats` | questboard: missions between agents (`submit` checks the branch in Git; `stats`: scoreboard per agent) | `post`: `--body/-b`, `--accept/-a`, `--to`, `--priority/-P 0-4`, `--parent`, `--target/-t`, `--type`, `--complex`, `--reviewer`; `setup`: `--type name=agent`; `board`: `--all`, `--json`; `reviewer ID <name>`; `submit`: `--result/-r`, `--branch`; the others: `--note/-n`; all: `--as <agent>` |
| `cognoia quest run` / `clean` | runner: an agent CLI does the `--to local` quests (or `--to codex` etc., with `[quest_agents]`), each in its own worktree | `run [ID]`: `--to`, `--review` (reviews what others did), `--model`, `--agent`, `--test`, `--timeout`, `--context`, `--once`, `--watch`, `--interval`, `--as`; `clean ID`: `--delete-branch` |
| `cognoia uninstall` | removes Cognoia from the project | `--yes/-y`, `--keep-data` |
| `cognoia mcp` / `cognoia hook <event>` | MCP server and hooks, called by the agents (no need to run them by hand) | |

### MCP server (8 consolidated tools, 9 with the questboard)

Started automatically by the agents through `cognoia mcp`:

| Tool | Purpose |
|---|---|
| `inspect_context` | context of a symbol and its neighbours; given a memory id, returns its full text |
| `query_brain` | search across symbols and memories |
| `trace_path` | path between two symbols |
| `graph_overview` | `stats`, `hubs`, `clusters`, `diagnostics`, `architecture`, `data`, `health`, `impact` (git diff), `tour` |
| `remember` | saves a memory with `what`/`why`/`where`/`learned` and `topic_key` |
| `session_summary` | end-of-session handoff |
| `memory_ops` | `history`, `confirm`, `supersede`, `topics`, `suggest_topic`, `compare`, `judge` |
| `sources` | external sources: `add` (folder, git URL, gitingest dump or file; runs in the background), `status`, `list`, `vec` (vectors for one folder) |
| `quest` | questboard (only once a board exists): `board`, `show`, `post`, `claim`, `note`, `submit`, `approve`, `reject`, `release`, `block`, `cancel` |

`inspect_context`, `query_brain`, `trace_path` and `graph_overview` accept `source="<name>"` to query an external source instead of the project.

Code results always come from the current branch only; memories apply across all branches. Unverified memories appear with `verified: false` and their content withheld.

---

## Credits and license

Inspired by combining the concepts of two open-source tools: **Graphify** (Graphify-Labs, Apache-2.0 / MIT) and **Graft** (AEndrix03, Apache-2.0). The Memory Protocol, session handoff, topics and memory curation adapt concepts from **Engram** (Gentleman-Programming, MIT). Distributed under **Apache-2.0** (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).
