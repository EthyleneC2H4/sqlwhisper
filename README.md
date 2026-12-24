# sqlwhisper

**English** · [简体中文](README.zh-CN.md) · [MIT](LICENSE)

Translate natural language into read-only SQLite queries. The Python workflow retrieves the schema, generates SQL, checks identifiers, executes the query and answers from the returned rows.

## A query you can check

**Question**　How many customers are VIP or PLUS members?

```sql
SELECT COUNT(*) FROM customers WHERE segment IN ('vip', 'plus')
```

**Result**　`(82,)`, or 82 customers. This is the measured result of the [reference query](eval/questions.jsonl) on the [bundled e-commerce database](src/text2sql_agent/sample_db.py) with seed 42. Other databases require a matching schema and glossary.

Run `uv run sqlwhisper init-db` followed by `uv run sqlwhisper eval --dry-run` to check the reference queries offline without a model call.

## Why sqlwhisper?

Most Text2SQL demos stop at "the LLM wrote some SQL." sqlwhisper treats that SQL as **untrusted input**: every identifier is whitelist-checked against the live schema before execution, every query runs inside a read-only jail, and a bounded self-correction loop feeds real errors back to the model instead of hoping for the best.

This repository is intended for learning and experimentation. It keeps the pipeline explicit while retaining practical safety mechanisms for running model-generated queries against a local SQLite database.

| | |
|---|---|
| 🧭 **Deterministic pipeline** | Link → retrieve → generate → validate → execute → summarize. Control flow lives in one readable file — no LangGraph/LlamaIndex abstraction tax. |
| 🛡️ **Hallucination firewall** | sqlglot static validation: SELECT-only, identifier whitelisting scoped like SQLite itself (CTEs, derived tables, UNION arms, output aliases). |
| 🔒 **Sandboxed execution** | `mode=ro` URI connection + SQLite authorizer callback + statement timeout + automatic `LIMIT` injection. |
| 🔁 **Bounded self-repair** | ≤3 attempts; validation errors, execution errors, timeouts, empty results *and* unusable LLM responses all feed back as structured repair hints. |
| 📚 **Experimental learning** | Successful question→SQL pairs can flow back into BM25 retrieval as a heuristic. This is not model training and does not guarantee better answers. |
| 🌐 **Truly bilingual** | Chinese or English questions in; CJK-aware lexical linking and language-matched answers out. |
| 🔌 **Dual backends** | Anthropic (default) or any OpenAI-compatible gateway (OpenCode Zen), behind one duck-typed interface. |

## Architecture

```mermaid
flowchart LR
    Q[Natural-language question] --> L[Lexical Schema Linking<br/>CJK bigrams]
    L --> S[M-Schema rendering<br/>+ business glossary evidence]
    Q --> R[BM25 few-shot retrieval<br/>incl. learned successes]
    S --> G[Structured output generation<br/>SQL + confidence + assumptions]
    R --> G
    G --> V[sqlglot static validation<br/>SELECT-only / identifier whitelist / LIMIT]
    V -->|failure · verbatim error fed back| G
    V --> E[Read-only sandbox execution<br/>URI mode=ro + authorizer + timeout]
    E --> A[Grounded answer summarization]
```

## Quickstart

Run the project from a source checkout with [`uv`](https://docs.astral.sh/uv/):

```bash
# install the locked dependencies
uv sync

# build the demo e-commerce database (deterministic, seeded)
uv run sqlwhisper init-db

# ask something — Chinese or English
uv run sqlwhisper ask "VIP 客户一共有多少位？"
```

```text
答案：VIP 客户一共有 23 位。
SQL:   SELECT COUNT(*) FROM customers WHERE segment = 'vip' LIMIT 200
耗时 6.2s · 尝试 1 次 · tokens 1,240 · 成本 ≈ $0.0000
```

Other commands:

```bash
uv run sqlwhisper ask "Top 5 products by revenue" --json     # machine-readable output
uv run sqlwhisper ask "..." --no-execute                     # validated SQL only, never executed
uv run sqlwhisper eval --dry-run                             # gold self-check, zero API calls
```

The bundled catalog, glossary, few-shot examples, and evaluation set describe the demo e-commerce schema created by `init-db`. `ask --db PATH` is a convenient debugging override only for databases with a compatible schema. To use a different schema, update the related context files as well; arbitrary SQLite databases are not a supported drop-in target for this learning project.

Configure your backend in `.env` (see [.env.example](.env.example)):

```bash
# Anthropic (default)
ANTHROPIC_API_KEY=sk-ant-...

# — or — OpenCode Zen free tier (OpenAI-compatible)
TEXT2SQL_PROVIDER=opencode
OPENCODE_API_KEY=...
TEXT2SQL_MAIN_MODEL=laguna-s-2.1-free
TEXT2SQL_FAST_MODEL=laguna-s-2.1-free
```

## How a question flows through

1. **Schema linking** — CJK-bigram lexical matching picks the relevant tables; below a column budget the full schema is injected.
2. **Context assembly** — an M-Schema rendering plus a business-glossary block ("VIP customer → `segment='vip'`"), plus top-k BM25 few-shot examples drawn from both the curated corpus and the learning store.
3. **Structured generation** — one call, JSON-schema-constrained output: `{sql, confidence, assumptions[], tables_used[]}`. Small-model shape slips are coerced honestly (missing confidence ⇒ `low`).
4. **Static validation** — parse (SQLite dialect) → exactly one statement → SELECT-only → identifier whitelist resolved *with SQLite scoping semantics*: CTE outputs (including aliased references), derived-table outputs, compound-SELECT arms, and GROUP BY/HAVING/ORDER BY alias references are all understood. Hallucinated identifiers are rejected with the exact reason.
5. **Sandboxed execution** — read-only connection, authorizer allow-list, timeout, row cap; `LIMIT 200` injected automatically when absent.
6. **Bounded self-correction** — failures feed the next attempt as a structured hint (`validation_error`, `execution_error`, `timeout`, `empty_result`, `response_error`) carrying the verbatim error text. Research consensus caps this at 3 attempts.
7. **Grounded answering** — the summarizer may only cite numbers present in the result set; if the polishing call fails, a deterministic fallback renders the actual rows so a successful execution is never lost.
8. **Experimental learning** — when enabled, successes persist to `data/learnings.jsonl` and re-enter retrieval next time. This heuristic can reinforce a bad example, so review or disable it when you need reproducible runs.

## Configuration reference

| Env var | Default | Purpose |
|---|---|---|
| `TEXT2SQL_PROVIDER` | `anthropic` | `anthropic` or `opencode` |
| `ANTHROPIC_API_KEY` | – | required for the Anthropic path |
| `OPENCODE_API_KEY` | – | required when provider = `opencode` |
| `TEXT2SQL_OPENCODE_BASE_URL` | `https://opencode.ai/zen/v1` | OpenAI-compatible endpoint |
| `TEXT2SQL_MAIN_MODEL` | `claude-opus-5` | SQL generation model |
| `TEXT2SQL_FAST_MODEL` | `claude-haiku-4.5` | answer-polishing model |
| `TEXT2SQL_MAX_ATTEMPTS` | `3` | self-correction budget |
| `TEXT2SQL_MAX_ROWS` | `200` | hard row cap per query |
| `TEXT2SQL_QUERY_TIMEOUT_S` | `30` | statement timeout |
| `TEXT2SQL_FEW_SHOT_K` | `3` | retrieved examples per question |
| `TEXT2SQL_DB_PATH` | `data/ecommerce.db` | target database |
| `TEXT2SQL_ENABLE_LEARNING` | `true` | read and write the experimental learning store |

## Safety model

| Layer | Mechanism |
|---|---|
| Generation contract | system prompt forbids mutation; output constrained to one SELECT |
| Static validation | sqlglot: single statement, SELECT-only, identifier whitelist, no `INTO` |
| Execution jail | SQLite `mode=ro` URI + `set_authorizer` allow-list + timeout + auto-LIMIT |

Defense in depth: even if a malicious statement survived validation, the authorizer denies writes, attaches, and pragmas at the C level.

## Evaluation

40 questions (zh/en × simple/moderate/challenging) against a deterministic seed-42 e-commerce database, scored by **multiset execution accuracy** — result sets compared, never strings; numeric values canonicalized while NULL and text remain distinct; order compared only when the question demands it; every gold query self-executes first and an authoring bug fails the whole run. Evaluation disables the learning store so questions and previous local runs cannot contaminate one another.

```bash
uv run sqlwhisper eval --dry-run          # gold self-check only, no API calls
uv run sqlwhisper eval --tag local-run    # full run → eval/EVALUATION.md
```

The Markdown report and `results.jsonl` are ignored local outputs, not a maintained baseline. When OpenCode reports `FreeUsageLimitError`, evaluation exits immediately with code 2 and leaves existing outputs untouched. Use `--pace-s` when experimenting with a rate-limited backend.

## Project structure

```text
src/text2sql_agent/
  pipeline.py        # orchestrator: the whole control flow
  linking.py         # CJK-aware lexical schema linking
  retriever.py       # BM25 few-shot (+ learning store)
  generator.py       # structured-output prompts & repair turns
  validator.py       # sqlglot hallucination firewall
  executor.py        # read-only sandboxed execution
  summarizer.py      # grounded answers + local fallback
  learnings.py       # success/failure store feeding retrieval
  llm.py             # Anthropic + OpenAI-compatible clients, retries
  config.py          # pydantic settings, .env loading
  cli.py             # ask / init-db / eval
eval/
  questions.jsonl    # 40 bilingual questions, machine-verified golds
  run_eval.py        # multiset execution-accuracy runner
scripts/
  build_eval_set.py  # scenario table + immediate gold verification
research/            # five survey reports backing the design choices
PLAN.md              # architecture decisions, milestones, trade-offs
tests/               # offline regression suite
```

## Design decisions (short version)

- **Hand-written workflow over agent frameworks** — the steps are enumerable; a state machine you can read beats a graph you can debug.
- **`confidence` is an enum, not a number** — structured output can't constrain numeric ranges, and the enum drives the empty-result repair policy.
- **Empty result ≠ success** — a low-confidence empty result triggers a repair round; high confidence trusts itself.
- Full rationale, survey citations, and the documented list of accepted low-severity trade-offs live in [PLAN.md](PLAN.md) and [research/](research/).

## License

[MIT](LICENSE)
