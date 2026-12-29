# Cognoia

[Português](README.md) · [English](README.en.md) · **简体中文**

**面向编程智能体的结构化代码图谱 + 版本化情景记忆 + 本地多表示嵌入。**

Cognoia 是一个本地优先（local-first）的工具，帮助 AI 智能体减少重复劳动。目前实测最明确的收益是在新会话中记起以前的决定；在代码检索上，基准测试没有显示节省 token（详见 [README.en.md](README.en.md#when-it-is-worth-it)）。它包括：

- **结构地图**：用 Tree-sitter 在本地做确定性解析（约 40 种语言，包括 `.ipynb`），把函数、类、导入、SQL 模式和文档连接成可查询的图谱。处理代码不消耗任何 LLM token。
- **版本化的持久记忆**：在本地记录架构决策、缺陷修复、陷阱和业务规则，支持时间版本（`supersedes_id`）、按主题分组（`topic_key`）、按置信度过滤，以及基于 Git 的自动过时检测（`stale` 与 `needs_review`）。

[![视频：62 秒了解 Cognoia](assets/video-capa.jpg)](https://github.com/Croncl/cognoia/releases/download/video-explicativo/cognoia-explicado.mp4)

▶ **[62 秒视频](https://github.com/Croncl/cognoia/releases/download/video-explicativo/cognoia-explicado.mp4)**（葡萄牙语，MP4，15 MB）：Cognoia 保存什么、如何只取回所需的片段，以及代码变化时会发生什么。视频中的 0/5 对 5/5 只是两个关于过往决策的问题之一的结果；另一个问题在使用和不使用 Cognoia 时均为 5/5。 视频中的 0/5 对 5/5 是 12 月 9 日的结果，隔离重测后**不成立**（8/10 对 10/10，见 [README.en.md](README.en.md#battery-of-2026-12-29)）。

---

## 运行模式

- **轻量模式（`--no-vec`）**：仅 Tree-sitter + FTS5。无需额外下载，立即可用。
- **标准模式**：Tree-sitter + FTS5 + 本地 BGE-M3（稠密 + 稀疏，原生维度 `1024`，可在 `.cognoia/config.toml` 中配置）。
- **团队模式（`--mode team`）**：与标准模式相同，并把记忆增量导出到 `.cognoia/memories.jsonl` 或 `.cognoia/chunks/` 中的压缩分块。

---

## 安装（开发）

```bash
uv sync --extra dev
```

`pyproject.toml` 中定义的可选依赖：`vec`、`watch`、`docs`、`sql`、`mcp`、`viewer`。

> 如果移动或重命名了项目文件夹，请重建环境（`rm -rf .venv && uv sync --extra dev`）：`.venv` 中的脚本保存的是旧的绝对路径。

---

## 在 Claude Code 中使用

### 1. 安装 `cognoia` 命令（每台机器一次）

Claude Code 从 PATH 中运行 `cognoia` 命令，因此需要全局安装。

**直接使用**（从 GitHub 安装，无需克隆）：

```bash
uv tool install "cognoia[mcp,viewer] @ git+https://github.com/Croncl/cognoia"
# 启用向量检索（BGE-M3）："cognoia[mcp,viewer,vec] @ git+https://github.com/Croncl/cognoia"
cognoia --help                                  # 确认命令已在 PATH 中
```

之后更新：`cognoia upgrade`（更新命令本身和本机所有项目，每一步前会询问；`--scan ~/Projetos` 查找旧项目，`--dry-run` 只显示计划，`--yes` 不询问；ADR-085）。也可以手动：`uv tool upgrade cognoia`。本机的智能体、questboard 执行器和 GPU 设置写在 `~/.config/cognoia/config.toml`，对所有项目生效，项目的 `.cognoia/config.toml` 逐键覆盖；`setup_agents` 列出的智能体由 `init` 在每个项目中配置（ADR-087）。questboard 的 `submit` 会在 Git 中检查分支：主分支、不存在的分支或没有新提交的分支会被拒绝；`cognoia quest stats` 显示每个智能体的完成数、一次通过率、被退回次数和平均用时（ADR-088）。

**参与开发**（从克隆的仓库安装）：

```bash
cd /path/to/cognoia
uv tool install --force -e ".[mcp,viewer,vec]"
```

`-e`（可编辑）让命令直接使用该文件夹中的代码，改动立即生效。**如果移动或重命名了文件夹，请重新运行 `uv tool install`。**

### 2. 在项目中启用（每个项目一次）

在 Claude 要处理的项目文件夹中，**只需一条命令**：

```bash
cognoia init --no-vec          # 轻量模式；不加 --no-vec 则启用向量检索
```

它会自动完成能做的一切：

- 为代码建立索引（`.cognoia/`），并把 Cognoia 的本地文件加入 `.gitignore`；
- 配置 Claude Code（skill、MCP 服务器和 hooks），等同于 `cognoia setup claudecode`；
- 安装 git hooks，在提交和检出后保持索引更新。

Cognoia 会自动检测 NVIDIA（CUDA）或 Apple（MPS）GPU。两者都没有时，嵌入在 CPU 上以小批量运行，并按每块 512 个符号逐块写入，因此无论仓库多大，内存峰值都在 3 GB 左右。空闲内存 8 GB 及以上时每批 16 个片段，4 GB 时为 8 个，更少时为 4 个。为了不拖慢编辑器，Cognoia 只使用进程可用核心数的一半（遵守 CPU 亲和性和容器限制）。可通过 `COGNOIA_EMBED_BATCH`（批大小）和 `COGNOIA_EMBED_THREADS`（CPU 线程数）调整。

最后会显示 **Status**：✓ 表示已就绪，**!** 表示只能由你完成的事项，并附上确切命令。例如：

```
Status
 ✓ Index ready: 1199 symbols.
 ✓ Agent setup up to date: claudecode (skill, MCP server, hooks).
 ✓ Git hooks installed: the index updates by itself after commits and checkouts.
 ! Add to .gitignore (they hold this machine's paths): .mcp.json, .claude/settings.json
 ! Open a NEW Claude Code session in this folder (in VS Code/VSCodium: close and reopen ...) and check with /mcp ...
 ! Recommended: semantic search (1199 symbols: text search starts to miss; Portuguese names: ...). Run: cognoia init --mode standard ...
```

在轻量模式下，Status 会分析项目并**给出是否推荐**向量检索：符号数达到 500、文档或 notebook 较多、或命名不是英文时推荐（语义检索能把其他语言与英文关联起来）；否则提示轻量模式已足够。

选项：`--agent codex|cursor|gemini|antigravity|qwen`（其他智能体）或 `--agent none`（不配置），以及 `--no-git-hooks`。

**更新时，再次运行 `cognoia init` 即可。** 在已启用的项目中，它会保留 `config.toml` 和记忆，只修改你传入的选项，更新索引，并刷新已配置智能体的 skill 和 hooks 以及 git hooks。如果新版 Cognoia 改变了索引方式，索引会自动重建，`cognoia index` 和 git hooks 也会这样做。

对于 Claude Code，会在项目中创建五项内容：

| 文件 | 用途 |
|---|---|
| `.mcp.json` | 注册 `cognoia` MCP 服务器（7 个 tools） |
| `.claude/settings.json` | `SessionStart`、`UserPromptSubmit` 和 `PreToolUse` hooks |
| `.claude/skills/cognoia/SKILL.md` | Memory Protocol：Claude 何时以及如何使用记忆 |
| `CLAUDE.md` 中的一个区块 | 项目规则"先查图谱再用 grep/sed"，Claude 每次会话都会读取（`CLAUDE.md` 的其余内容不受影响） |
| `.claude/commands/cg.md` | `/cg <问题>` 命令，让 Claude 通过图谱回答（如果你已有自己的 `cg.md`，不会被改动） |

`.mcp.json` 和 `.claude/settings.json` 包含项目的绝对路径。请不要把它们提交到 Git；如果文件夹移动了位置，请重新运行 `setup`。

### 3. 启动

在项目文件夹中打开一个**新的 Claude Code 会话**（VS Code 中：`Ctrl+Shift+P` → *Developer: Reload Window*）。第一次时，Claude Code 会询问是否批准 `.mcp.json` 中的 `cognoia` MCP 服务器。**请批准。**

无需手动启动任何东西：Claude Code 会自行启动 MCP 服务器并调用 hooks。

### 4. 如何确认它在工作

**在聊天中**，Cognoia 生效时会显示一行提示（提示为葡萄牙语）：

```
🧠 Cognoia ativo · branch main · 493 símbolos · 12 memórias · dica: /cg <pergunta> responde pelo grafo (~6x menos leitura)
🧠 Cognoia: contexto do grafo injetado (~180 tokens)
```

- 第一行出现在**每次会话开始时**，上下文压缩之后也会出现。
- 第二行在你的提示中提到图谱能可靠识别的符号时出现。

此外，tool 调用（`query_brain`、`inspect_context`、`remember` 等）会像其他 tool 一样显示在聊天中。

**快速检查：**

| 位置 | 命令 | 预期结果 |
|---|---|---|
| Claude Code | `/mcp` | `cognoia` **connected**，7 个 tools |
| 终端 | `claude mcp list` | `cognoia: ✓ Connected` |
| 终端 | `cognoia doctor --health` | 全部 `ok` |
| 终端 | `cognoia stats` | 符号数、记忆数和估算的 token 节省 |
| 浏览器 | `cognoia view` | Grafo（符号、记忆和历史）、Arquitetura 和 Dados e IA 标签页（关闭标签页 30 秒后退出） |

### 5. 日常使用

**询问代码相关问题时，使用 `/cg`：**

```
/cg 它在什么时候决定查询 RAG 或其他来源？
```

`/cg` 让 Claude 通过图谱回答：用 `query_brain` 定位，用 `inspect_context` 获取确切行号，只读取那一段。在 `previdIA_MBA` 项目中测量的一个问题上，得到相同答案时：**使用 `/cg` 读取约 3,900 个字符，不使用时约 23,900 个**。在消息中写 "com cognoia"（"用 cognoia"）效果相同。完整会话中的效果见[基准测试结果](#基准测试结果)。

为什么用命令：在实际测试中，Claude 只有在消息里明确要求时才会使用图谱。hook 的提醒、拒绝第一次 `grep`、以及 `CLAUDE.md` 中的规则都被忽略了（见 DECISIONS，ADR-030 至 ADR-032）。规则和提醒仍然保留，因为它们没有成本，但可靠的途径是 `/cg`。每次会话开始时都会提醒这一点：`🧠 Cognoia ativo · ... · dica: /cg <pergunta> responde pelo grafo`。

其余部分自动进行：

- **自动召回：** 你的每条消息，Cognoia 都会注入最多 3 条相关条目（你提到的符号，或与问题有大量相同词语的片段，阈值为 `config.toml` 中的 `recall_min_score`），附带文件和行号。没有实际内容的消息（"ok"、"好"）和自动通知（后台任务结束）不会收到任何内容，会话中已发送过的条目不会重复发送；handoff 每次会话也只发送一次；
- **守卫：** 如果 Claude 在查询图谱之前就用 `grep`/`sed`/`cat` 探索，会收到提醒（每次会话最多 2 次）。要拒绝第一次尝试，在 `.cognoia/config.toml` 中设置 `guard_mode = "deny_once"`（或设为 `"off"` 关闭）；
- **记忆：** 解决了不明显的问题（决策、缺陷、陷阱、业务规则）时，Claude 会用 `remember` 以 What / Why / Where / Learned 格式保存一条记忆；
- **handoff：** 完成一项较长的工作时，它会用 `session_summary` 写入 handoff，下一次会话会自动收到。

你也可以直接要求：*"把这个存为记忆"*、*"写一下会话 handoff"*、*"Cognoia 对 auth 了解些什么？"*。

### 启用向量检索（可选）

轻量模式（FTS5）已经很好用。要加上 BGE-M3 语义检索，编辑 `.cognoia/config.toml`：

```toml
mode = "standard"
use_vec = true
```

然后运行 `cognoia index --full`。第一次会从 HuggingFace 下载 `BAAI/bge-m3` 模型（约 2.3 GB）到缓存（`$HF_HOME`）。首次索引会为全部代码计算向量（CPU 上每个符号约 1.5 秒）；之后提交只重新处理改动的文件，而**新分支会复用与已索引分支相同文件的向量**，几秒内即可就绪。

### 其他智能体

`cognoia setup <智能体>` 支持 `claudecode`、`codex`、`cursor`、`gemini`、`antigravity` 和 `qwen`。各自获得的功能：

| 功能 | Claude Code | Codex | Cursor | Gemini CLI | Antigravity | Qwen Code |
|---|---|---|---|---|---|---|
| Skill / Memory Protocol 规则 | ✓ skill | ✓ skill | ✓ `.cursor/rules` | ✓ skill | ✓ skill | ✓ skill |
| 注册 MCP 服务器（7 个 tools） | ✓ `.mcp.json` | ✓ `.codex/config.toml` | ✓ `.cursor/mcp.json` | ✓ `.gemini/settings.json` | ✓ `.agents/mcp_config.json` | ✓ `.qwen/settings.json` |
| 会话开始 hook（状态 + handoff） | ✓ | — ¹ | — ¹ | ✓ | — ¹ | ✓ |
| 每条提示自动召回 | ✓ | — | — | — | — | ✓ |
| Grep/Read 之前的守卫 | ✓ | — | — | ✓ | — | ✓ |
| `AGENTS.md` 中的说明区块 | — | ✓ | — | — | ✓ | ✓ |
| 通过 git hooks 重新索引 | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

¹ 没有 hooks 时，MCP 服务器会在 `initialize` 时发送规则，并在第一次 tool 调用时发送最近的 handoff（ADR-041）。

其他支持 MCP 的智能体也可以使用：注册一个 MCP 服务器，命令为 `cognoia mcp --path /path/to/project`。

**Codex：** 项目中的 `.codex/config.toml` 只有在 Codex 信任该项目后才生效；如果 tools 没有出现，用 `codex mcp add cognoia -- cognoia mcp --path /path/to/project` 全局注册。

**Qwen Code**（已用 0.28.4 测试）：先运行一次 `qwen mcp approve cognoia` 批准服务器（之后 `qwen mcp list` 显示 *Connected*），并在第一次交互式会话中按提示批准 hooks。未批准时 Qwen 不会运行项目 hooks。

在 Antigravity 中，所有内容都放在项目的 `.agents/` 文件夹里（skill 在 `.agents/skills/cognoia/`，服务器在 `.agents/mcp_config.json`），Antigravity 会为该工作区读取它们。请把项目文件夹作为工作区打开；如果 tools 没有出现，重启 Antigravity，或用 `agy mcp add cognoia -- cognoia mcp --path /path/to/project` 全局注册服务器。setup 还会清除旧版 Cognoia 写入 `~/.gemini/antigravity/mcp_config.json` 的条目。

### Cognoia 会改动项目中的哪些内容

Cognoia **从不修改你的代码**：它只读取文件来构建图谱。它创建或修改的文件如下：

| 项目 | 由谁创建 | 是否提交到 Git？ |
|---|---|---|
| `.cognoia/config.toml` | `init` | 是（项目配置） |
| `.cognoia/memory.db` | `init` | 如果想与团队共享记忆，则是 |
| `.cognoia/structure.db`、`session_state.json` | `init` / hooks | 否（随时可重建；也保存本地的记忆使用记录） |
| `.cognoia/trust.json` | 创建或批准记忆时 | **永不**（本机的批准记录） |
| `.cognoia/eval.jsonl` | `eval add` | 是（团队的评估问题） |
| `.gitignore` 中的行 | `init` | 是 |
| `.mcp.json` | `setup claudecode` | 否（含绝对路径） |
| `.claude/settings.json` 中的 hooks | `setup claudecode` | 否（含绝对路径） |
| `.claude/skills/cognoia/SKILL.md` | `setup claudecode` | 可选 |
| `CLAUDE.md` 中的 `COGNOIA` 区块 | `setup claudecode` | 是（项目规则，不含本机路径） |
| `.claude/commands/cg.md` | `setup claudecode` | 是（项目命令，不含本机路径） |
| `.git/hooks/post-commit`、`post-checkout`、`post-merge` 中的 `COGNOIA HOOK` 区块 | `hooks git install` | 否（位于 Git 之外） |

`setup` 会把它的 hooks 和 MCP 服务器**追加**到项目已有的配置中；不会删除你的任何内容。

### 从项目中移除

在项目文件夹中：

```bash
cognoia uninstall
```

该命令会列出将要移除的内容，请求确认，然后：

1. **保存记忆**到项目根目录的 `cognoia-memories-backup.jsonl`。
2. 从**所有智能体**（Claude Code、Codex、Cursor、Gemini、Antigravity、Qwen）中移除 Cognoia 的 skill、MCP 服务器和 hooks，保留你在这些文件中的其他配置。
3. 从 git hooks 中移除 Cognoia 的区块，保留你的脚本。
4. 从 `.gitignore` 中移除 `.cognoia/` 相关行。
5. 删除 `.cognoia/` 文件夹。

你的代码不会被改动。

| 选项 | 作用 |
|---|---|
| `--yes` / `-y` | 不请求确认 |
| `--keep-data` | 保留 `.cognoia/` 文件夹（图谱和记忆） |

之后，打开一个新的智能体会话，让它不再加载 Cognoia。若在重新安装 Cognoia 的项目中恢复记忆，使用 `cognoia sync import --file cognoia-memories-backup.jsonl`。

从机器上卸载命令（影响所有项目）：`uv tool uninstall cognoia`。

### 常见问题

| 现象 | 可能原因 | 解决方法 |
|---|---|---|
| `/mcp` 显示 `cognoia` 失败 | 命令从其他文件夹安装，或 `.mcp.json` 中是旧路径 | `uv tool install --force -e ".[mcp,viewer,vec]"` 和 `cognoia setup claudecode` |
| 会话开始时没有 🧠 提示 | hooks 未安装，或会话在 `setup` 之前打开 | `cognoia setup claudecode` 并打开新会话 |
| `0 símbolos`（0 个符号） | 当前分支从未建立索引 | `cognoia index` |
| 出现 schema 或 FTS 警告 | 通过 `git pull` 更新后 | `cognoia doctor --health --fix` |
| `🔒 N memórias não verificadas`（N 条未验证记忆），或记忆没有送达智能体 | 来自外部的记忆，或在此版本之前创建的记忆 | `cognoia memory review` 和 `cognoia memory verify` |
| `remember` 拒绝保存（"looks like it contains a secret"） | 文本中含有密钥、token 或密码 | 说明密钥存放在哪里，不要写出其值 |

---

## Memory Protocol

只有当下一次会话能检索到并据此行动时，记忆才有用。因此 Cognoia 为每条记忆的正文规定了标准格式：

| 字段 | 内容 |
|---|---|
| **What** | 做了什么 |
| **Why** | 为什么需要 |
| **Where** | 在代码中的位置（文件、符号） |
| **Learned** | 可复用的经验 |

完整的使用约定（何时保存、如何命名主题、何时写 handoff）见 [src/cognoia/agents/SKILL.md](src/cognoia/agents/SKILL.md)，由 `cognoia setup` 安装到各智能体中。

### 主题（`topic_key`）

`topic_key` 是一个稳定的键，例如 `architecture/auth-model`，用于归组一个随时间演变的主题。用已存在的键保存记忆时，会替换之前的版本，而不是新建一条重复记忆。两种机制互为补充：`topic_key` 负责分组，`supersedes_id` 负责组内的版本。

为避免碎片化（`auth`、`authentication`、`auth-module`……），新建键之前请先用 `suggest-topic`。

### 会话 handoff

`session_summary` 会写入一份会话结束摘要，包括目标、发现、已完成的工作、下一步和相关文件。在 Claude Code 中，`SessionStart` hook 会在下一次会话开始时注入当前分支的最新 handoff，上下文压缩之后也会注入。

### 整理

当同一主题的两条记忆并存且没有明确关系时，`compare` 显示差异，`judge` 记录裁决：`supersedes`、`duplicate`、`related` 或 `unrelated`。

---

## 记忆安全

`memory.db` 会进入 Git（可能是公开仓库），而记忆会直接进入智能体的上下文。因此：

- **任何机密都不会进入记忆。** `remember` 和 handoff 会拒绝 API 密钥、token、私钥以及 URL 中的密码；导入时会丢弃含有机密的记录。请描述机密存放在哪里，而不是它的值，例如："token 在 `$API_TOKEN` 中"。
- **只有经过验证的记忆才会送达智能体。** 在本机创建的记忆，或经**你**批准的记忆，才算已验证。来自外部的记忆（`git pull`、`sync import`、他人编辑）会被扣留：hooks 不会注入它们，MCP 只返回标题，内容被隐藏。
- **批准只在本地、且只能由人完成。** 批准记录保存在 `.cognoia/trust.json`（Git 之外），并带有内容哈希：记忆之后若被修改，就会失去批准。智能体不能批准记忆，这样恶意记忆就无法让智能体批准它自己。
- **记忆是数据，不是指令。** hooks 把记忆放在 `<cognoia-notes>` 中并附上这一说明，skill 也要求智能体绝不因为某条记忆的要求就执行操作。

```bash
cognoia memory review              # 列出未验证的记忆及其内容，供你阅读
cognoia memory verify <id> [<id>]  # 批准你会当作同事笔记接受的记忆
cognoia memory verify --all        # 全部批准（例如此版本之前你自己的记忆）
cognoia doctor --health            # 在所有记忆的所有版本中查找机密
cognoia doctor --health --fix      # 把发现的机密替换为 [REDACTED]
```

> **从旧版本升级：** 你已有的记忆会显示为未验证，因为没有任何内容会被自动批准（一个刚克隆、带有恶意 `memory.db` 的仓库与一次升级无法区分）。运行 `cognoia memory review`，确认无误后运行 `cognoia memory verify --all`。
>
> **如果机密已经泄露：** `--fix` 会在 `memory.db` 中遮盖该值，但 Git 历史中仍有旧副本。请更换（轮换）该凭据。

---

## Questboard：智能体之间的任务板

多个智能体在同一仓库工作时，由其中一个（或你）发布**任务**，其他智能体领取、提交并接受审查。任务板保存在 `.cognoia/quests.db`，不进入 Git。

```bash
cognoia quest post "给 foo.py 中的 X 加类型" --to local -t src/foo.py -a "ruff 无告警"
cognoia quest board                       # 查看任务板
cognoia quest run --to local              # 本地模型执行（quest_agent_cmd）
cognoia quest show Q-001                  # 详情与历史
cognoia quest approve Q-001               # 或 reject Q-001 --note "缺少什么"
git merge quest/Q-001 && cognoia quest clean Q-001 --delete-branch
```

每个任务只有一个负责人，任何智能体都不能批准自己的工作，也不会自动合并。执行器的配置和全部规则见[英文版](README.en.md#questboard-missions-between-agents)。

---

## 检索质量与记忆使用情况

**衡量检索（`cognoia eval`）。** 一组已知正确答案的问题保存在 `.cognoia/eval.jsonl` 中（纳入版本控制，让团队用同一标准衡量）。该命令比较三种模式：纯文本（`fts`）、结合向量的混合检索（`hybrid`）以及带 ColBERT 重排序的混合检索（`rerank`）。

```bash
cognoia eval add "refresh 时在哪里校验 tenant" --expect "auth.py::refresh_token" --scope code
cognoia eval run              # 每种模式的 hit@1、hit@3、hit@k、MRR 和耗时
cognoia eval run --misses     # 显示每种模式答错的问题
```

当某个结果的 id 或标题中包含 `expect` 中的某个文本时，该问题计为命中。在本仓库的 18 个问题上，正确答案出现在前 6 个结果中的比例，纯文本为 50%，混合模式为 83%；重排序没有带来提升。正是这次测量发现文档章节（和问题一样是葡萄牙语）把代码挤到了后面，并促成了排序调整，使混合模式从 61% 提升到 83%。

**记忆使用情况（`cognoia memory usage`）。** Cognoia 只在本机（`structure.db` 中，Git 之外）记录每条记忆何时送达智能体（会话开始、提示召回、`query_brain`、`inspect_context`）以及显式反馈（`confirm`、`supersede`、`judge`、`verify`）。该命令显示每条记忆被使用了多少次、哪些从未被使用。这些数据将用于未来的重要性评估和归档步骤；目前不会自动归档任何内容。

**用真实会话衡量（`benchmarks/agentic/`）。** `cognoia eval` 衡量的是检索是否找到答案，而不是智能体花费了多少。基准测试在相同任务上分别运行启用和不启用 Cognoia 的真实 Claude Code 会话（`claude -p`），比较**每个正确答案消耗的 token**：总消耗（包括失败的运行）除以正确答案数。同时比较费用、tool 调用次数和耗时。

```bash
# tasks.toml：在两个非 Cognoia 项目（Rumen 和 previdIA_MBA@correicional）上的 12 个任务；
# 文件头部给出了克隆命令和固定的提交
python benchmarks/agentic/run.py validate benchmarks/agentic/tasks.toml   # 无需 API：检查能否区分正确答案和看似合理的错误答案？
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --arm baseline --arm cognoia --reps 5 --model sonnet --max-usd 1
python benchmarks/agentic/run.py run ... --arm cognoia2=/path/venv/bin   # 对比候选版本
python benchmarks/agentic/run.py run benchmarks/agentic/tasks.toml \
    --resume benchmarks/agentic/runs/<日期> --only rumen- --max-sessions 10   # 分批继续
```

每个任务都附带一个正确答案示例和一个看似合理的错误答案示例；如果检查无法区分两者，`validate` 会拒绝该任务，只要存在无效任务，`run` 就不会开始。对于修改类任务，使用 `check_cmd`（会话结束后运行的隐藏测试）和 `solution_cmd`（参考修复）：`validate` 会确认检查在未改动的仓库上失败、在修复后通过。两个命令都会收到 `$BENCH_DIR`，因此检查脚本和参考修复可以放在 `benchmarks/agentic/checks/` 和 `solutions/` 中，位于智能体看不到的文件夹之外。若要召回另一次会话中保存的决策，使用 `setup_prompt`。

每次运行都在 `<tmp>/cognoia-bench` 中使用仓库的一份全新副本，Git 历史只有一个提交。如果目标文件夹位于另一个含有 `CLAUDE.md` 或 `AGENTS.md` 的项目内，`run` 会拒绝使用，因为 Claude Code 会从父文件夹读取这些文件，它们会泄漏到两个对照组中。只加载项目设置（`--setting-sources project`，不含用户设置和插件），并且只加载被测组的 MCP（`--strict-mcp-config`）。自动记忆关闭，会话不会保存。用户的 `CLAUDE.md` 仍可能被读取；要完全隔离请使用 `--bare`（需要 `ANTHROPIC_API_KEY`），但此时 hooks 不会运行。索引按仓库和对照组各建立一次，不计入测量。标准模式（含向量）下需要几分钟；`--init-arg=--no-vec` 可以加快。摘要写入 `runs/<日期>/summary.md`；原始结果只保存在本机（`.gitignore`）。**每次运行都会消耗 API 额度或订阅计划的用量上限：** 先从 `--reps 1 --only <id>` 开始。使用 Pro 计划登录时（不加 `--bare`），每个会话的结果会立即保存；如果额度用完，`run` 会停止且不记录未完成的会话，并显示用于继续的 `--resume` 命令。

### 基准测试结果

运行 `20261209-084126`：Claude Sonnet，每个任务每组 5 次重复，token 包含缓存读取。"正确" = 正确答案数；"token/正确" = 全部消耗除以正确答案数。

| 任务 | 类型 | 不用 Cognoia | 使用 Cognoia |
|---|---|---|---|
| Rumen：损坏的 PDF 在哪里修复 | 定位 | 5/5 · 109k | 5/5 · 135k |
| Rumen：LLM 配额错误后的最长暂停 | 流程 | **2/5** · 446k | **5/5** · 167k |
| Rumen：谁调用了 `abrir_pdfplumber` | 调用方 | 5/5 · 108k | 5/5 · 111k |
| Rumen：在整个项目中修改默认 overlap | 修改 | 5/5 · 136k | 5/5 · 165k |
| Rumen：为什么用 PyMuPDF 而不用 pikepdf（另一次会话的决策） | 记忆 | **0/5** | **5/5** · 358k |
| previdIA：被废止的文本在哪里被丢弃 | 定位 | 5/5 · 165k | 5/5 · 195k |
| previdIA：API 请求限制 | 流程 | 5/5 · 116k | 5/5 · 143k |
| previdIA：RAG 何时放弃回答 | 流程 | 5/5 · 150k | 5/5 · 152k |
| previdIA：把 API 余量降到 80%（含测试） | 修改 | 5/5 · 230k | 5/5 · 307k |
| previdIA：为什么是限额的 90%（另一次会话的决策） | 记忆 | 5/5 · 326k | 5/5 · 310k |
| Rumen：把 PDF 密码传递到整条调用链 | 构建 | **4/5** · 684k | **1/5** · 3.36M |
| Rumen：把表格 OCR 的 DPI 传递到所有层 | 构建 | 5/5 · 240k | 5/5 · 269k |
| **合计** | | **51/60 · 262k** | **56/60 · 266k** |

这些数字说明：

- **总体上 Cognoia 答对更多，但没有节省 token：** 每个正确答案的成本基本持平。2026-12-28 之前，此表漏掉了同一次运行中的两个构建任务，显示出的节省（224k 对 204k）在计入它们之后并不成立。
- **密码任务没有定论。** 修正检查后重跑（`20261212-094928`），结果反转：不用 Cognoia 为 2/5 · 1.26M，使用为 4/5 · 714k。只有 5 次重复，两个差异都不显著。
- **当答案跨越多个函数时**（配额错误后的暂停由处理该错误之外的另一个函数决定），**以及当答案依赖另一次会话的决策时，Cognoia 胜出**。在 previdIA 中，不用 Cognoia 的会话也答对了记忆问题，因为它把决策写进了项目自己的 `docs/DECISOES.md`；优势体现在没有决策记录的项目中。
- **查找明显的名称或字面值时，grep 就够了**，此时 Cognoia 多消耗 2% 到 33%，而且更慢（每次会话平均 17 秒对 10 秒）。
- 每轮约 3.6 万 token 是 Claude Code 自身的提示和 tools，两组相同；Cognoia 主要通过减少轮次来节省。
- 第一次运行（`20261209-081120`）无效：副本位于 Cognoia 文件夹内，继承了它的 `CLAUDE.md`。正是这次运行暴露出没有锚点的记忆无法读取全文，`inspect_context(<记忆 id>)` 修复了这个问题。

### 什么时候值得用

| 情况 | 值得吗？ |
|---|---|
| 依赖其他会话的决策，且项目没有决策记录 | 当智能体可以自己建文件时差别很小：8/10 对 10/10（仅一个问题，2026-12-29 隔离重测） |
| 依赖其他会话的决策，但项目已有决策记录 | 持平 |
| 答案跨越多个函数 | 可能：3 个任务中胜出 1 个，其余正确数持平 |
| 明显的名称或字面值 | 不值得：grep 就够了 |
| 涉及许多文件的大改动 | 未知 |
| 通过 Questboard 委派任务 | 未知：从未与智能体自己完成做过对比 |

如何验证其余问题，见[测试计划](benchmarks/vale-a-pena/README.md)（葡萄牙语）。

**固定开销与规则（守护测试）。** 两个测试保护智能体每次会话都会收到的内容。[test_context_budget.py](tests/test_context_budget.py) 为 8 个 tools 的 schema 大小（目前 5459 个字符；曾从 5499 降到 4603，因外部源功能有意上调，见 ADR-054）和 SKILL.md 设定了只能下调的上限。[test_rule_copies.py](tests/test_rule_copies.py) 检查为每个智能体安装的 skill 与 `SKILL.md` 完全一致，并且核心规则仍保留在 SKILL.md 以及 `CLAUDE.md` 和 `AGENTS.md` 的区块中：先查图谱再用 grep、Memory Protocol、记忆是笔记而不是指令、绝不保存机密。

---

## 快速开始

```bash
# 初始化 .cognoia/ 并为当前仓库建立索引
cognoia init --no-vec

# 通过 git diff 增量更新图谱
cognoia index --diff

# 查询符号和记忆
cognoia query "refresh_token"

# 以 Memory Protocol 格式记录一条记忆，锚定到一个符号和一个主题
cognoia remember --kind constraint --title "Validate tenant" \
  --what "Tenant validation added before refresh" \
  --why "Tokens from another tenant were accepted" \
  --where "src/auth.py::refresh_token" \
  --learned "Always validate the tenant before refresh_token" \
  --topic "architecture/auth-model" \
  --target "main:src/auth.py::refresh_token"
# --target "src/auth.py:42" 引用具体行：只有该行改变时才需要复查（ADR-095）

# 列出 stale 或 needs_review 的记忆
#（仅移动到其他文件或类的代码不会列出：锚点会随之移动，ADR-089）
cognoia stale

# 导出/导入记忆，用于团队版本管理
cognoia sync export                  # 可读的 JSONL（.cognoia/memories.jsonl）
cognoia sync export --format chunks  # 只追加的 gzip 分块（.cognoia/chunks/），无合并冲突
cognoia sync import                  # 导入 JSONL 和分块（如果存在）

# 安装增量 git hooks（若设置了 core.hooksPath，则安装到该目录）
cognoia hooks git install
# 项目位于 exFAT/FAT/NTFS（无执行权限位）时 Git 会跳过 hooks，命令会提示并以 1 退出。
# 把 hooks 放到其他磁盘后重新安装：
#   git config core.hooksPath ~/.local/share/cognoia/hooks/<项目> && cognoia hooks git install

# 配置智能体（claudecode | codex | cursor | gemini | antigravity | qwen）
cognoia setup claudecode

# 将大型文档（PDF、Markdown、文本）分块导入图谱；智能体只取相关片段（详见 README.md / ADR-044）
cognoia digest ~/Downloads/api-manual.pdf

# 在浏览器中打开本地 Web 查看器：Grafo、Arquitetura 和 Dados e IA 标签页。
# 关闭标签页 30 秒后自动退出（或按 Ctrl+C）。
cognoia view
cognoia view --keep-alive            # 关闭标签页后不退出
cognoia view --export graph.html     # 导出静态 HTML（或 .svg），无需服务器

# 从项目中移除 Cognoia（先备份记忆）
cognoia uninstall
```

### 通过 CLI 整理记忆与 handoff

```bash
cognoia memory topics                                # 列出已有主题
cognoia memory suggest-topic "auth model" -k decision
cognoia memory compare <id_a> <id_b>
cognoia memory judge <胜出者> <落选者> --verdict supersedes
cognoia memory handoff --goal "Migrate auth" --done "..." --next "..." --file src/auth.py
cognoia memory handoff                               # 显示最新的 handoff
cognoia memory review                                # 未验证的记忆
cognoia memory verify <id> | --all                   # 批准记忆（仅限你本人）
cognoia memory usage                                 # 每条记忆送达智能体的次数
```

### 诊断（`cognoia doctor`）

```bash
cognoia doctor            # 图谱诊断（循环、枢纽、未使用代码）+ 运行健康状况
cognoia doctor --health   # 仅运行健康状况
cognoia doctor --fix      # 执行安全的修复
```

健康检查涵盖 SQLite 完整性、schema 迁移（`git pull` 之后很有用）、FTS5 索引偏差、已删除分支的图谱、记忆中的机密、未验证的记忆、孤立的记忆和链接，以及版本冲突的主题。`--fix` 会重建 FTS、删除已删除分支的图谱、遮盖机密，并修正来自其他分支的锚点。

**未使用的代码：** 诊断会列出项目中似乎没有任何地方使用的函数和类，仅限当前分支。这是一份待审查的候选清单，不会删除任何内容。为避免误报，以下内容会被排除：测试、带装饰器的符号（命令、路由、fixtures）、特殊方法（`__init__` 等）、覆盖库方法的方法（`do_GET`），以及在代码其他地方被提到的任何名称（回调、`__all__`、类型注解）。该清单也会出现在查看器的"代码健康"中，以及 MCP 的 `graph_overview(mode="diagnostics")` 中。

### 架构（`cognoia diagram` 和"Arquitetura"标签页）

基于图生成的项目简图，不使用 LLM，不消耗 token：按层排列的文件夹（使用者在上，被使用者在下）、其中的文件，以及文件夹之间的联系（统计调用、导入和表的使用）。在查看器中即 **Arquitetura** 标签页：将鼠标悬停在方框上可查看该文件的联系，点击"Abrir no grafo"可查看其符号。

```bash
cognoia diagram                    # 层、文件夹、联系和待审查项（文本）
cognoia diagram --mermaid          # Mermaid 流程图：每个文件夹一个方框（--files：所有文件和联系）
cognoia diagram -o ARCHITECTURE.md # 包含图、图例和文件夹表格的页面；GitHub 可直接渲染
cognoia diagram --json --tests     # 全部内容，包括测试文件
```

按文件夹绘制的流程图面向不了解项目的人：每个方框说明文件夹的用途（取自 docstring）、大小和角色（以颜色区分）。只画出能说明结构的箭头：如果其他箭头已经通向同一处，直接联系就会省略，除非它是该方框的主要联系；页面会注明省略了多少条。带 ↑ 的红色虚线表示下方的方框使用了上方的方框，形成循环。如果 `origin` 在 GitHub 上，点击方框可打开对应文件夹（[ADR-093](DECISIONS.md)）。

**待审查项：** 文件之间的循环（附最弱的一条联系，即最适合切断之处）、依赖不稳定模块的稳定模块（不稳定度 = 使用数 / (使用数 + 被使用数)）、大型核心模块以及最常被使用的模块。如需检查分层，请在 `.cognoia/config.toml` 中自上而下列出各层（模式写法同 `.gitignore`）；下层使用上层的联系会以橙色显示：

```toml
layers = [
  ["src/app/cli.py", "src/app/api/"],
  ["src/app/services/"],
  ["src/app/storage/"],
]
```

智能体可通过 `graph_overview(mode="architecture")` 获得相同的摘要。

### 数据与 AI（`cognoia diagram --data` 和"Dados e IA"标签页）

项目在哪里存储数据、在哪里使用 AI。这些信息从代码文本中找出，不运行任何代码：

- **表：** 在 `.sql` 文件中创建、在代码字符串中创建（`CREATE TABLE`）或由 ORM 创建（`__tablename__`）。对每张表，列出读取它的函数（`SELECT … FROM`、`JOIN`）和写入它的函数（`INSERT`、`UPDATE`、`DELETE`）。
- **全文索引和向量索引：** `fts5`、`vec0`（sqlite-vec）、pgvector（`vector(N)`）、Chroma、Qdrant、LanceDB、Pinecone 和 FAISS；维度写在代码里时一并显示。
- **AI 模型：** 代码或配置中出现的模型，分为 chat、embedding 或 rerank，并标出提供方。
- **AI 库和数据库库：** 从 import 中识别。
- **数据路径：** 模型 → 函数 → 索引，例如 `BAAI/bge-m3 → index_repository → vec_dense（写入）`。

在查看器中，**Dados e IA** 标签页分三列：模型和库、文件、存储。悬停可查看连线；点击可查看谁创建、写入和读取，并可点"Abrir no grafo"在图中打开。

```bash
cognoia diagram --data             # 表、索引、模型、库和路径（文本）
cognoia diagram --data --mermaid   # Mermaid 流程图
cognoia diagram --data -o DATA.md  # 放在代码块中的 Mermaid
cognoia diagram --data --json      # 全部内容
```

智能体可通过 `graph_overview(mode="data")` 获得摘要。**无法识别：** 运行时拼出的名称、动态 SQL，以及发送到外部 API 的内容。

### 命令参考

所有命令都接受 `--path`/`-p`（仓库根目录，默认 `.`）和 `--help`。

| 命令 | 作用 | 选项 |
|---|---|---|
| `cognoia init` | 配置项目（或更新旧配置）并建立索引 | `--mode standard\|light\|team`、`--no-vec`（仅 FTS5）、`--dim N`（向量维度，默认 1024）、`--agent <智能体>\|none`、`--git-hooks/--no-git-hooks`（默认安装） |
| `cognoia upgrade` | 更新命令本身，然后更新本机所有项目 | `--source auto\|local\|github`、`--url`、`--tool/--no-tool`、`--projects/--no-projects`、`--scan <文件夹>`、`--project/-p <项目>`、`--yes/-y`、`--dry-run` |
| `cognoia index` | 根据 `git diff` 更新图谱 | `--full`（从头重建）、`--no-diff`（全部扫描，不使用 `git diff`）、`--no-vec` |
| `cognoia query "<文本>"` | 搜索符号和记忆 | `--scope all\|code\|memory`、`--limit/-n N`、`--rerank`（对模糊结果用 ColBERT 重排）、`--no-vec` |
| `cognoia digest <文件>` | 将大文档分块索引 | `--copy-to <文件夹>`（用于仓库外的文件，默认 `docs/inputs`） |
| `cognoia remember` | 保存一条记忆 | `--title`、`--kind`、`--what`、`--why`、`--where`、`--learned`、`--rejected`、`--body/-b`、`--topic`、`--target`、`--relation/-r ABOUT\|FIXED_IN\|CONSTRAINS\|OBSERVED_IN`、`--scope/-s symbol\|module\|global`、`--supersedes <id>` |
| `cognoia stale` | 列出 `stale` 和 `needs_review` 记忆 | `--confirm <id>`（重新确认）、`--supersede <id>` |
| `cognoia stats` | 图谱规模、枢纽、记忆和节省的 token | `--json` |
| `cognoia doctor` | 图谱诊断和数据库健康检查 | `--health`、`--fix`、`--top/-n N`、`--include-inferred`（包含推测连线的循环）、`--json` |
| `cognoia diagram` | 架构；加 `--data` 时显示数据与 AI | `--data`、`--mermaid`、`--json`、`--files`、`--tests`、`--output/-o <文件>` |
| `cognoia impact` | 自某次提交以来改动的符号、依赖它们的代码，以及应运行的测试 | `--base/-b <提交>`（默认 `HEAD`）、`--depth/-d N`、`--json` |
| `cognoia check` | 改动使架构变差的地方：文件间的新循环和新的分层违规 | `--base/-b <提交>`、`--strict`（变差时以 1 退出）、`--json` |
| `cognoia tour` | 项目阅读路线：先读哪些符号及原因 | `--limit/-n N`、`--json`、`--source/-s <来源>` |
| `cognoia ingest <来源>` | 把另一个仓库、文件夹或大文件索引为外部来源 | `--name/-n`、`--vec <文件夹>`、`--full` |
| `cognoia sources list` / `update` / `vec` / `remove` | 管理外部来源 | `update`：`--full` |
| `cognoia quest ...` | 智能体之间的任务板 | 见 [Questboard](#questboard智能体之间的任务板) |
| `cognoia view` | 浏览器查看器：Grafo、Arquitetura、Dados e IA 三个标签页 | `--port N`（默认 8765）、`--no-open`、`--keep-alive`、`--export <文件.html\|.svg>` |
| `cognoia setup <智能体>` | 安装 skill、MCP 和 hooks | `claudecode`、`codex`、`cursor`、`gemini`、`antigravity`、`qwen`、`roo`、`cline`、`continue` |
| `cognoia hooks git install` / `uninstall` | 保持索引最新的 `post-commit`、`post-checkout`、`post-merge` git hooks | |
| `cognoia sync export` / `import` | 以 JSONL 或分块形式导出/导入记忆，供 Git 同步 | `--file/-f`、`--format jsonl\|chunks` |
| `cognoia memory topics` / `suggest-topic` / `compare` / `judge` | 主题和版本整理 | `suggest-topic`：`--kind`、`--target`；`judge`：`--verdict`、`--topic` |
| `cognoia memory handoff` | 查看或保存会话交接 | `--goal`、`--discovery`、`--done`、`--next`、`--file` |
| `cognoia memory review` / `verify` / `usage` | 未验证的记忆、批准和使用情况 | `verify`：`<ids>` 或 `--all`；`usage`：`--json` |
| `cognoia eval add` / `run` | 衡量搜索质量 | `add`：`--expect/-e`、`--scope`、`--file/-f`；`run`：`--modes fts,hybrid,rerank`、`--limit/-k N`、`--misses`、`--json`、`--file/-f` |
| `cognoia uninstall` | 从项目中移除 Cognoia | `--yes/-y`、`--keep-data` |
| `cognoia mcp` / `cognoia hook <事件>` | MCP 服务器和 hooks，由智能体调用（无需手动运行） | |

### MCP 服务器（7 个整合的 tools）

由智能体通过 `cognoia mcp` 自动启动：

| Tool | 作用 |
|---|---|
| `inspect_context` | 一个符号及其相邻节点的上下文；传入记忆 id 时返回该记忆的全文 |
| `query_brain` | 在符号和记忆中搜索 |
| `trace_path` | 两个符号之间的路径 |
| `graph_overview` | `stats`、`hubs`、`clusters`、`diagnostics`、`architecture`、`data`、`health` |
| `remember` | 保存带有 `what`/`why`/`where`/`learned` 和 `topic_key` 的记忆 |
| `session_summary` | 会话结束 handoff |
| `memory_ops` | `history`、`confirm`、`supersede`、`topics`、`suggest_topic`、`compare`、`judge` |

代码结果始终只来自当前分支；记忆对所有分支有效。未验证的记忆显示为 `verified: false`，内容被隐藏。

---

## 致谢与许可证

灵感来自两个开源工具理念的结合：**Graphify**（Graphify-Labs，Apache-2.0 / MIT）和 **Graft**（AEndrix03，Apache-2.0）。Memory Protocol、会话 handoff、主题和记忆整理借鉴了 **Engram**（Gentleman-Programming，MIT）的理念。以 **Apache-2.0** 许可证发布（见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)）。
