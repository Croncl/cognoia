"""Where a file touches data and AI: tables and indexes it creates, reads or writes, AI models
it names and AI/database libraries it imports (ADR-050).

Regex over the whole source text (SQL lives inside strings, model names inside literals and
config values), so it sees what the tree-sitter extractor does not. Only what is written in
the file is found: a table or model name built at runtime, dynamic SQL and what is sent to an
external API stay invisible. Kept free of `extract` imports so both extractors can use it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

from cognoia.storage.db import CodeNodeInput

# Bump when the scanner finds new things: the indexer then rescans every unchanged file once.
DATA_REFS_VERSION = "1"

SQL_ENGINES = frozenset({"table", "view", "fts5", "fts4", "fts3", "vec0", "pgvector", "tsvector", "rtree"})
VECTOR_ENGINES = frozenset({"vec0", "pgvector", "chroma", "qdrant", "faiss", "lancedb", "pinecone"})
TEXT_ENGINES = frozenset({"fts5", "fts4", "fts3", "tsvector"})


@dataclass
class DataRef:
    kind: str  # 'store' | 'model' | 'library'
    name: str  # table/collection, model id, or library label
    op: str  # store: create | read | write; model: use; library: import
    line: int
    engine: str = ""  # store: table, view, fts5, vec0, chroma...; model: chat | embedding | rerank; library: category
    detail: str = ""  # model: provider; library: module; store create: the statement head
    dim: int | None = None
    node_id: str = ""  # innermost symbol holding the line (the file node when none)


def store_category(engine: str) -> str:
    """Store family of a data engine: vector, text_index or relational."""
    if engine in VECTOR_ENGINES:
        return "vector"
    if engine in TEXT_ENGINES:
        return "text_index"
    return "relational"


# ---------- SQL ----------
_QUOTE_OPEN = r"[`\"\[]?"
_QUOTE_CLOSE = r"[`\"\]]?"
_NAME = r"(?P<name>[A-Za-z_][\w$]*(?:\.[A-Za-z_][\w$]*)?)"
_CREATE_RE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:(?P<virtual>VIRTUAL)\s+)?(?P<what>TABLE|VIEW)\s+"
    r"(?:IF\s+NOT\s+EXISTS\s+)?" + _QUOTE_OPEN + _NAME + _QUOTE_CLOSE
    + r"(?=\s*\(|\s+USING\b|\s+AS\b)(?:\s+USING\s+(?P<using>\w+))?",
    re.IGNORECASE,
)
_WRITE_RE = re.compile(
    r"\b(?P<kw>INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|DELETE\s+FROM|MERGE\s+INTO)\s+"
    + _QUOTE_OPEN + _NAME + _QUOTE_CLOSE + r"(?![\w$])",
    re.IGNORECASE,
)
_UPDATE_RE = re.compile(
    r"\b(?P<kw>UPDATE(?:\s+OR\s+\w+)?)\s+" + _QUOTE_OPEN + _NAME + _QUOTE_CLOSE + r"\s+SET\b", re.IGNORECASE
)
_READ_RE = re.compile(
    r"\b(?P<kw>FROM|JOIN)\s+" + _QUOTE_OPEN + _NAME + _QUOTE_CLOSE + r"(?![\w$]|\s*\(|\s+import\b)",
    re.IGNORECASE,
)
_SQL_VERB = re.compile(r"\b(?:select|insert|update|delete|replace)\b", re.IGNORECASE)
_SQL_CLAUSE = re.compile(r"\b(?:from|into|where|values|set|join)\b", re.IGNORECASE)
_PY_IMPORT_LINE = re.compile(r"^\s*from\s+[\w.]+\s+import\b")
_DIM_RE = re.compile(r"\b(?:float|int8|bit)\s*\[\s*(\d+)\s*\]|\b(?:vector|halfvec)\s*\(\s*(\d+)\s*\)", re.IGNORECASE)
_NOT_TABLES = frozenset({
    "a", "an", "the", "this", "that", "these", "those", "which", "where", "select", "values", "set",
    "lateral", "dual", "only", "unnest", "json_each", "json_tree", "generate_series", "table", "it",
    "here", "there", "now", "then", "file", "disk", "memory", "stdin", "stdout",
})


def _line_of(starts: list[int], pos: int) -> int:
    lo, hi = 0, len(starts)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if starts[mid] <= pos:
            lo = mid
        else:
            hi = mid
    return lo + 1


def _window(lines: list[str], line: int) -> str:
    return "\n".join(lines[max(0, line - 2) : line + 1])


_COMMENT_STARTS = ("#", "//", "--", "/*", "*")


def _looks_like_sql(keyword: str, lines: list[str], line: int) -> bool:
    """Upper-case SQL is taken as is; lower case needs a statement around it (prose says "from")
    and must not sit on a comment line."""
    if keyword.isupper():
        return True
    if line - 1 < len(lines) and lines[line - 1].lstrip().startswith(_COMMENT_STARTS):
        return False
    win = _window(lines, line)
    return bool(_SQL_VERB.search(win)) and len(_SQL_CLAUSE.findall(win)) >= 1


def _table_name(raw: str) -> str | None:
    name = raw.rsplit(".", 1)[-1]
    if name.lower() in _NOT_TABLES or len(name) < 2 or name.lower().startswith(("sqlite_", "pragma_")):
        return None
    return name


def _scan_sql(text: str, lines: list[str], starts: list[int]) -> list[DataRef]:
    refs: list[DataRef] = []
    for m in _CREATE_RE.finditer(text):
        name = _table_name(m.group("name"))
        if name is None:
            continue
        line = _line_of(starts, m.start())
        using = (m.group("using") or "").lower()
        what = m.group("what").lower()
        body = text[m.end() : m.end() + 1500]
        depth, end = 0, len(body)
        for i, ch in enumerate(body):  # the column list: up to the matching parenthesis
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth <= 0:
                    end = i
                    break
        body = body[:end]
        dim_m = _DIM_RE.search(body)
        dim = int(dim_m.group(1) or dim_m.group(2)) if dim_m else None
        if what == "view":
            engine = "view"
        elif using:
            engine = using
        elif re.search(r"\b(?:vector|halfvec)\s*\(", body, re.IGNORECASE):
            engine = "pgvector"
        elif re.search(r"\btsvector\b", body, re.IGNORECASE):
            engine = "tsvector"
        else:
            engine = "table"
        head = f"CREATE {'VIRTUAL ' if m.group('virtual') else ''}{what.upper()} {name}"
        refs.append(DataRef("store", name, "create", line, engine, head + (f" USING {using}" if using else ""), dim))

    for regex, op in ((_WRITE_RE, "write"), (_UPDATE_RE, "write"), (_READ_RE, "read")):
        for m in regex.finditer(text):
            line = _line_of(starts, m.start())
            kw = m.group("kw").split()[0]
            src_line = lines[line - 1] if line - 1 < len(lines) else ""
            if op == "read" and (
                _PY_IMPORT_LINE.match(src_line)
                or re.search(r"\bDELETE\s+$", text[max(0, m.start() - 12) : m.start()], re.IGNORECASE)
            ):
                continue
            if not _looks_like_sql(kw, lines, line):
                continue
            name = _table_name(m.group("name"))
            if name is not None:
                refs.append(DataRef("store", name, op, line))
    return refs


# ---------- ORM and vector databases ----------
_ORM_RE = re.compile(r"__tablename__\s*=\s*[\"']([A-Za-z_][\w]*)[\"']")
_CHROMA_RE = re.compile(
    r"\.(get_or_create_collection|create_collection|get_collection)\(\s*(?:name\s*=\s*)?[\"']([\w.\-]+)[\"']"
)
_QDRANT_RE = re.compile(r"collection_name\s*=\s*[\"']([\w.\-]+)[\"']")
_LANCE_RE = re.compile(r"\.(create_table|open_table)\(\s*[\"']([\w.\-]+)[\"']")
_PINECONE_RE = re.compile(r"\.(Index|create_index)\(\s*(?:name\s*=\s*)?[\"']([\w.\-]+)[\"']")
_FAISS_RE = re.compile(r"\bfaiss\.(Index\w+)\(\s*(\d+)?")
_CALL_BEFORE = re.compile(r"\.(\w+)\([^()]*$")
_WRITE_CALLS = ("create", "recreate", "upsert", "upload", "insert", "add", "delete", "update", "set")


def _scan_vector_libs(text: str, starts: list[int], libs: set[str]) -> list[DataRef]:
    refs: list[DataRef] = []
    for m in _ORM_RE.finditer(text):
        refs.append(DataRef("store", m.group(1), "create", _line_of(starts, m.start()), "orm", "__tablename__"))
    if "chromadb" in libs:
        for m in _CHROMA_RE.finditer(text):
            op = "read" if m.group(1) == "get_collection" else "create"
            refs.append(DataRef("store", m.group(2), op, _line_of(starts, m.start()), "chroma", m.group(1)))
    if "qdrant_client" in libs:
        for m in _QDRANT_RE.finditer(text):
            call = _CALL_BEFORE.search(text[max(0, m.start() - 200) : m.start()])
            fn = call.group(1) if call else ""
            op = "create" if "create" in fn else "write" if fn.startswith(_WRITE_CALLS) else "read"
            refs.append(DataRef("store", m.group(1), op, _line_of(starts, m.start()), "qdrant", fn))
    if "lancedb" in libs:
        for m in _LANCE_RE.finditer(text):
            op = "create" if m.group(1) == "create_table" else "read"
            refs.append(DataRef("store", m.group(2), op, _line_of(starts, m.start()), "lancedb", m.group(1)))
    if "pinecone" in libs:
        for m in _PINECONE_RE.finditer(text):
            op = "create" if m.group(1) == "create_index" else "read"
            refs.append(DataRef("store", m.group(2), op, _line_of(starts, m.start()), "pinecone", m.group(1)))
    if "faiss" in libs:
        for m in _FAISS_RE.finditer(text):
            dim = int(m.group(2)) if m.group(2) else None
            refs.append(DataRef("store", f"faiss:{m.group(1)}", "create", _line_of(starts, m.start()), "faiss", m.group(1), dim))
    return refs


# ---------- libraries ----------
# module (or prefix) -> (label, category). Category: llm | framework | local_model | vector | database.
_PY_LIBS: dict[str, tuple[str, str]] = {
    "anthropic": ("Anthropic SDK", "llm"), "openai": ("OpenAI SDK", "llm"),
    "google.genai": ("Google GenAI", "llm"), "google.generativeai": ("Google Generative AI", "llm"),
    "vertexai": ("Vertex AI", "llm"), "mistralai": ("Mistral", "llm"), "cohere": ("Cohere", "llm"),
    "groq": ("Groq", "llm"), "ollama": ("Ollama", "llm"), "litellm": ("LiteLLM", "llm"),
    "together": ("Together AI", "llm"), "replicate": ("Replicate", "llm"),
    "huggingface_hub": ("Hugging Face Hub", "llm"), "voyageai": ("Voyage AI", "llm"),
    "dashscope": ("DashScope", "llm"),
    "langchain": ("LangChain", "framework"), "langgraph": ("LangGraph", "framework"),
    "llama_index": ("LlamaIndex", "framework"), "haystack": ("Haystack", "framework"),
    "dspy": ("DSPy", "framework"), "semantic_kernel": ("Semantic Kernel", "framework"),
    "crewai": ("CrewAI", "framework"), "autogen": ("AutoGen", "framework"),
    "pydantic_ai": ("Pydantic AI", "framework"), "fastmcp": ("MCP", "framework"), "mcp": ("MCP", "framework"),
    "transformers": ("Transformers", "local_model"), "sentence_transformers": ("Sentence Transformers", "local_model"),
    "FlagEmbedding": ("FlagEmbedding", "local_model"), "vllm": ("vLLM", "local_model"),
    "llama_cpp": ("llama.cpp", "local_model"), "onnxruntime": ("ONNX Runtime", "local_model"),
    "fastembed": ("FastEmbed", "local_model"),
    "sqlite_vec": ("sqlite-vec", "vector"), "chromadb": ("Chroma", "vector"), "qdrant_client": ("Qdrant", "vector"),
    "faiss": ("FAISS", "vector"), "lancedb": ("LanceDB", "vector"), "pinecone": ("Pinecone", "vector"),
    "pymilvus": ("Milvus", "vector"), "weaviate": ("Weaviate", "vector"), "pgvector": ("pgvector", "vector"),
    "hnswlib": ("hnswlib", "vector"), "annoy": ("Annoy", "vector"), "usearch": ("USearch", "vector"),
    "redisvl": ("RedisVL", "vector"),
    "sqlite3": ("SQLite", "database"), "aiosqlite": ("SQLite", "database"), "apsw": ("SQLite", "database"),
    "psycopg": ("PostgreSQL", "database"), "psycopg2": ("PostgreSQL", "database"), "asyncpg": ("PostgreSQL", "database"),
    "sqlalchemy": ("SQLAlchemy", "database"), "sqlmodel": ("SQLModel", "database"), "peewee": ("Peewee", "database"),
    "tortoise": ("Tortoise ORM", "database"), "django.db": ("Django ORM", "database"),
    "pymongo": ("MongoDB", "database"), "motor": ("MongoDB", "database"), "redis": ("Redis", "database"),
    "duckdb": ("DuckDB", "database"), "pymysql": ("MySQL", "database"), "mysql": ("MySQL", "database"),
    "clickhouse_connect": ("ClickHouse", "database"), "neo4j": ("Neo4j", "database"),
    "elasticsearch": ("Elasticsearch", "database"), "opensearchpy": ("OpenSearch", "database"),
}
_JS_LIBS: dict[str, tuple[str, str]] = {
    "@anthropic-ai/sdk": ("Anthropic SDK", "llm"), "openai": ("OpenAI SDK", "llm"),
    "@google/genai": ("Google GenAI", "llm"), "@google/generative-ai": ("Google Generative AI", "llm"),
    "ollama": ("Ollama", "llm"), "@mistralai/mistralai": ("Mistral", "llm"), "cohere-ai": ("Cohere", "llm"),
    "groq-sdk": ("Groq", "llm"), "@huggingface/inference": ("Hugging Face Inference", "llm"),
    "ai": ("Vercel AI SDK", "framework"), "@ai-sdk": ("Vercel AI SDK", "framework"),
    "langchain": ("LangChain", "framework"), "@langchain": ("LangChain", "framework"),
    "llamaindex": ("LlamaIndex", "framework"), "@modelcontextprotocol/sdk": ("MCP", "framework"),
    "@xenova/transformers": ("Transformers.js", "local_model"), "@huggingface/transformers": ("Transformers.js", "local_model"),
    "chromadb": ("Chroma", "vector"), "@qdrant/js-client-rest": ("Qdrant", "vector"),
    "@pinecone-database/pinecone": ("Pinecone", "vector"), "@lancedb/lancedb": ("LanceDB", "vector"),
    "vectordb": ("LanceDB", "vector"), "sqlite-vec": ("sqlite-vec", "vector"), "pgvector": ("pgvector", "vector"),
    "hnswlib-node": ("hnswlib", "vector"), "@zilliz/milvus2-sdk-node": ("Milvus", "vector"),
    "weaviate-client": ("Weaviate", "vector"),
    "pg": ("PostgreSQL", "database"), "postgres": ("PostgreSQL", "database"), "@neondatabase/serverless": ("PostgreSQL", "database"),
    "mysql2": ("MySQL", "database"), "mysql": ("MySQL", "database"), "better-sqlite3": ("SQLite", "database"),
    "sqlite3": ("SQLite", "database"), "sqlite": ("SQLite", "database"), "mongoose": ("MongoDB", "database"),
    "mongodb": ("MongoDB", "database"), "redis": ("Redis", "database"), "ioredis": ("Redis", "database"),
    "@prisma/client": ("Prisma", "database"), "drizzle-orm": ("Drizzle", "database"), "knex": ("Knex", "database"),
    "typeorm": ("TypeORM", "database"), "sequelize": ("Sequelize", "database"), "kysely": ("Kysely", "database"),
    "duckdb": ("DuckDB", "database"), "@supabase/supabase-js": ("Supabase", "database"),
}
_PY_IMPORT_RE = re.compile(r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b|import[ \t]+([\w., \t]+))", re.MULTILINE)
_JS_IMPORT_RE = re.compile(
    r"(?:\bfrom\s+|\brequire\(\s*|\bimport\(\s*|^\s*import\s+)[\"']([@\w][\w@./\-]*)[\"']", re.MULTILINE
)


def _python_lib(module: str) -> tuple[str, str, str] | None:
    parts = module.split(".")
    for key in (".".join(parts[:2]), parts[0]):
        if key in _PY_LIBS:
            return (*_PY_LIBS[key], key)
    if parts[0].startswith("langchain"):
        return ("LangChain", "framework", parts[0])
    return None


def _js_lib(spec: str) -> tuple[str, str, str] | None:
    parts = spec.split("/")
    pkg = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
    for key in (pkg, parts[0]):
        if key in _JS_LIBS:
            return (*_JS_LIBS[key], pkg)
    return None


def _scan_libraries(text: str, starts: list[int], language: str | None) -> list[DataRef]:
    refs: list[DataRef] = []
    if language == "python":
        for m in _PY_IMPORT_RE.finditer(text):
            mods = [m.group(1)] if m.group(1) else [p.split(" as ")[0].strip() for p in m.group(2).split(",")]
            for mod in mods:
                lib = _python_lib(mod.strip()) if mod.strip() else None
                if lib is not None:
                    refs.append(DataRef("library", lib[0], "import", _line_of(starts, m.start()), lib[1], lib[2]))
    elif language in ("javascript", "typescript", "tsx", "jsx"):
        for m in _JS_IMPORT_RE.finditer(text):
            lib = _js_lib(m.group(1))
            if lib is not None:
                refs.append(DataRef("library", lib[0], "import", _line_of(starts, m.start()), lib[1], lib[2]))
    return refs


# ---------- models ----------
_LITERAL_RE = re.compile(r"([\"'`])([A-Za-z0-9][A-Za-z0-9._:/@\-]{2,100})\1")
_CONFIG_VALUE_RE = re.compile(r"^\s*[\w.\-]*model[\w.\-]*\s*[:=]\s*([A-Za-z0-9][\w.:/@\-]{2,100})\s*$", re.MULTILINE | re.IGNORECASE)
_FILE_EXT_RE = re.compile(r"\.(?:py|js|ts|tsx|json|ya?ml|toml|md|txt|html|css|sql|db|csv|png|jpe?g|gif|svg|sh|lock|cfg|ini|pdf|onnx|bin|gguf|safetensors|pt)$", re.IGNORECASE)
_RERANK = re.compile(r"rerank|colbert", re.IGNORECASE)
_EMBED = re.compile(
    r"embed|(?:^|/)(?:bge|gte|e5|multilingual-e5)-|all-minilm|all-mpnet|paraphrase-|(?:^|/)voyage-\d|jina-clip|(?:^|/)m3e-",
    re.IGNORECASE,
)
_CHAT = re.compile(
    r"(?:^|/)(?:claude|gpt|chatgpt|o[1-9]-(?:mini|pro|preview)|gemini|gemma|llama|codellama|mistral|mixtral|ministral|codestral|"
    r"pixtral|qwen|qwq|deepseek|phi-?\d|command-r|grok|kimi|moonshot|glm|yi-|falcon|starcoder|granite|olmo|nemotron|sonar)",
    re.IGNORECASE,
)
# Written as "key=Provider" words, not as quoted names: this file must not show up as using models.
_ORG_PROVIDER = dict(w.replace("_", " ").split("=") for w in (  # noqa: SIM905
    "baai=BAAI qwen=Alibaba_(Qwen) alibaba-nlp=Alibaba deepseek-ai=DeepSeek meta-llama=Meta mistralai=Mistral "
    "google=Google models=Google microsoft=Microsoft intfloat=Microsoft_(intfloat) "
    "sentence-transformers=Sentence_Transformers jinaai=Jina_AI nomic-ai=Nomic mixedbread-ai=Mixedbread "
    "openai=OpenAI anthropic=Anthropic thenlper=Alibaba_(GTE) colbert-ir=ColBERT cohere=Cohere "
    "moonshotai=Moonshot thudm=Zhipu zai-org=Zhipu nvidia=NVIDIA ibm-granite=IBM"
).split())
# First matching prefix of the model's own name wins (order matters).
_NAME_PROVIDER = [tuple(w.replace("_", " ").split("=")) for w in (  # noqa: SIM905
    "claude=Anthropic gpt=OpenAI chatgpt=OpenAI text-embedding-0=Google text-embedding=OpenAI o1=OpenAI o3=OpenAI "
    "o4=OpenAI gemini=Google gemma=Google llama=Meta codellama=Meta mistral=Mistral mixtral=Mistral "
    "ministral=Mistral codestral=Mistral pixtral=Mistral qwen=Alibaba_(Qwen) qwq=Alibaba_(Qwen) deepseek=DeepSeek "
    "command=Cohere embed-=Cohere rerank-=Cohere voyage=Voyage_AI bge=BAAI jina=Jina_AI nomic=Nomic "
    "mxbai=Mixedbread all-minilm=Sentence_Transformers all-mpnet=Sentence_Transformers "
    "paraphrase=Sentence_Transformers multilingual-e5=Microsoft_(intfloat) e5=Microsoft_(intfloat) phi=Microsoft "
    "kimi=Moonshot moonshot=Moonshot glm=Zhipu grok=xAI gte=Alibaba_(GTE) colbert=ColBERT granite=IBM "
    "nemotron=NVIDIA sonar=Perplexity yi-=01.AI falcon=TII starcoder=BigCode olmo=Ai2"
).split()]


def classify_model(name: str) -> tuple[str, str] | None:
    """`(kind, provider)` when `name` reads like a model id, else None. Kind: chat | embedding | rerank."""
    if (
        not name[-1].isalnum()
        or "://" in name
        or name.count("/") > 2
        or name.count("@") > 1
        or _FILE_EXT_RE.search(name)
    ):
        return None
    base = name.rsplit("/", 1)[-1]
    if _RERANK.search(name) and ("-" in base or "/" in name):
        kind = "rerank"
    elif _EMBED.search(name) and ("-" in base or "/" in name):
        kind = "embedding"
    elif _CHAT.search(name) and (any(c.isdigit() for c in base) or "latest" in base or ":" in base):
        kind = "chat"
    else:
        return None
    org = name.split("/", 1)[0].lower() if "/" in name else ""
    provider = _ORG_PROVIDER.get(org, "")
    if not provider:
        low = base.lower()
        provider = next((p for prefix, p in _NAME_PROVIDER if low.startswith(prefix)), org or "")
    return kind, provider


def _scan_models(text: str, starts: list[int], file_kind: str) -> list[DataRef]:
    refs: list[DataRef] = []
    found: list[tuple[str, int]] = [(m.group(2), m.start()) for m in _LITERAL_RE.finditer(text)]
    if file_kind == "config":
        found += [(m.group(1), m.start(1)) for m in _CONFIG_VALUE_RE.finditer(text)]
    for name, pos in found:
        cls = classify_model(name)
        if cls is not None:
            refs.append(DataRef("model", name, "use", _line_of(starts, pos), cls[0], cls[1]))
    return refs


_EMBED_DIM_RE = re.compile(r"\b\w*dim\w*\s*(?::\s*\w+\s*)?[=:]\s*(\d{2,5})\b", re.IGNORECASE)


# ---------- entry points ----------
def scan_data_refs(text: str, *, language: str | None, file_kind: str) -> list[DataRef]:
    """Every data/AI reference in one file's text, in line order; `node_id` is left empty."""
    if file_kind not in ("code", "schema", "config", "notebook"):
        return []
    lines = text.splitlines()
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    lang = "python" if file_kind == "notebook" else language
    refs = _scan_sql(text, lines, starts)
    if file_kind != "schema":
        libs = _scan_libraries(text, starts, lang)
        refs += libs
        refs += _scan_vector_libs(text, starts, {r.detail for r in libs})
        models = _scan_models(text, starts, file_kind)
        dims = {int(m.group(1)) for m in _EMBED_DIM_RE.finditer(text)}
        embedding = [r for r in models if r.engine == "embedding"]
        if len(dims) == 1 and len({r.name for r in embedding}) == 1:
            for r in embedding:  # `embedding_dim = 1024` next to the only embedding model of the file
                r.dim = next(iter(dims))
        refs += models
    seen: set[tuple[str, str, str, int]] = set()
    out: list[DataRef] = []
    for r in sorted(refs, key=lambda r: (r.line, r.kind, r.name)):
        key = (r.kind, r.name, r.op, r.line)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def attach_holders(refs: Iterable[DataRef], nodes: list[CodeNodeInput], file_node_id: str) -> list[DataRef]:
    """Set each ref's `node_id` to the innermost symbol around its line (tables and the file
    itself do not hold code; the file node is the fallback)."""
    spans = sorted(
        (n for n in nodes if n.kind not in ("file", "table", "interface", "doc_section") and n.start_line and n.end_line),
        key=lambda n: (n.end_line - n.start_line, n.start_line),
    )
    out = list(refs)
    for r in out:
        r.node_id = next((n.id for n in spans if n.start_line <= r.line <= n.end_line), file_node_id)
    return out


def table_nodes_from_refs(
    branch: str, rel_path: str, refs: list[DataRef], taken: set[str]
) -> list[CodeNodeInput]:
    """Graph nodes for SQL tables created in code (a `CREATE TABLE` inside a string), so
    queries elsewhere link to them like to a `.sql` table. Ids taken by a symbol are skipped."""
    out: list[CodeNodeInput] = []
    for r in refs:
        if r.kind != "store" or r.op != "create" or r.engine not in SQL_ENGINES:
            continue
        node_id = f"{branch}:{rel_path}::{r.name}"
        if node_id in taken:
            continue
        taken.add(node_id)
        sig = r.detail + (f" ({r.dim}d)" if r.dim else "")
        out.append(
            CodeNodeInput(
                id=node_id,
                branch=branch,
                kind="interface" if r.engine == "view" else "table",
                name=r.name,
                signature=sig,
                start_line=r.line,
                end_line=r.line,
                signature_hash=hashlib.sha256(sig.encode("utf-8")).hexdigest(),
                body_hash=hashlib.sha256(f"{rel_path}:{sig}".encode()).hexdigest(),
                content_for_fts=f"{sig}\n{rel_path}",
            )
        )
    return out
