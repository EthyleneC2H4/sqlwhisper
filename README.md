<div align="center">

# 🗣️ sqlwhisper 💾

**A SQLite Text-to-SQL learning lab.**

Natural language in; validated read-only SQL, an inspected execution trace, and
a grounded answer out.

[English](./README.md) | [简体中文](./README.zh-CN.md)

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Dialect](https://img.shields.io/badge/dialect-SQLite-lightgrey)

</div>

sqlwhisper exposes the same context and SQL safety services through three modes:

| Mode | What it does | Installation |
|---|---|---|
| `workflow` | Fixed link → generate → validate → execute → repair flow. This is the default. | `uv sync` |
| `agent` | A native model tool loop over six bounded database tools. | `uv sync` |
| `langgraph` | The same decision and tool steps orchestrated by a LangGraph `StateGraph`. | `uv sync --extra langgraph` |

The project is for controlled local learning experiments. It supports SQLite,
Anthropic, and an OpenAI-compatible OpenCode endpoint. It does not publish a
live-model accuracy baseline.

## Run from a clone

The supported usage is a source checkout. The package wheel contains the Python
package only; it does not bundle `data/`, `eval/`, or repository scripts.

```bash
git clone https://github.com/EthyleneC2H4/sqlwhisper.git
cd sqlwhisper
uv sync
cp .env.example .env
# Add the API key for the provider selected in .env.

uv run sqlwhisper init-db
uv run sqlwhisper ask "VIP 客户一共有多少位？"
```

An existing `.env` remains active: the CLI loads it without overwriting process
environment variables. The default e-commerce configuration points to
`data/ecommerce.db`, `data/catalog.json`, `data/glossary.md`,
`data/few_shot.jsonl`, and `data/learnings.jsonl`.

Choose a mode explicitly when comparing behavior:

```bash
uv run sqlwhisper ask "Top 5 products by revenue" --mode workflow
uv run sqlwhisper ask "Top 5 products by revenue" --mode agent --trace trace.json

uv sync --extra langgraph
uv run --extra langgraph sqlwhisper ask "Top 5 products by revenue" \
  --mode langgraph --trace trace.json
```

`agent` and `langgraph` require the selected provider and model to support native
tool calls. This requirement is explicit: sqlwhisper does not silently replace
the tool loop with text generation when a model lacks tool support.

## Context manifests and Chinook

A context manifest binds knowledge to one database:

```json
{
  "database_id": "chinook",
  "db_path": "chinook.db",
  "catalog_path": "catalog.json",
  "glossary_path": "glossary.md",
  "few_shot_path": "few_shot.jsonl",
  "learnings_path": "learnings.jsonl"
}
```

Paths are resolved relative to the manifest. The catalog, glossary, few-shot,
and learnings sidecars may be absent. The manifest, catalog, glossary, and
few-shot file are each capped at 1 MiB; memory is capped at 8 MiB and 10,000
non-empty audit entries. Agent reads also share the remaining run deadline.
`database_id` and `db_path` are required. The e-commerce demo uses the
configuration defaults above; Chinook supplies the checked-in manifest at
`data/chinook/context.json`.

The pinned Chinook SQL fixture is included in the repository. Build its database
offline, then ask against its complete context:

```bash
uv run python scripts/setup_chinook.py
uv run sqlwhisper ask "Which artist has the most albums?" \
  --context data/chinook/context.json --mode workflow
```

The setup script verifies both compressed and decompressed SHA-256 hashes,
builds a temporary SQLite database, runs integrity and foreign-key checks, and
atomically installs `data/chinook/chinook.db`. It refuses to replace an existing
file unless `--force` is supplied.

`--db PATH` is a debugging override. It cannot be combined with `--context`, and
a bare non-demo database does not inherit the e-commerce sidecars.

## Agent tools, limits, and output

The tool modes expose `list_tables`, `get_schema`, `search_context`,
`search_values`, `submit_sql`, and `finish`. The host validates typed arguments,
rejects repeated calls, validates identifiers against the live schema, and
executes through the same read-only SQLite service used by `workflow`.

Default agent limits are 8 model decisions, 12 tool calls, 3 SQL submissions,
and 120 seconds for the complete run, including retries. Schema context is capped
at 12,000 characters. Schemas with at most 50 columns include all tables; wider
schemas start with the top 3 lexical tables plus the shortest paths that connect
those seeds. A stop reason records which limit ended an unfinished run.

Useful controls:

```bash
uv run sqlwhisper ask "..." --no-values
uv run sqlwhisper ask "..." --no-execute --trace trace.json
uv run sqlwhisper ask "..." --json
uv run sqlwhisper ask "..." --summary llm
```

`--no-values` removes `search_values` from agent modes. `--no-execute` also
removes value search; `submit_sql` validates without executing, and `finish`
returns validated SQL without making data claims. `--trace` writes public model
and tool events, timing, outcomes, selected tables/sources, and usage. It excludes
hidden reasoning and provider-private reasoning content.

Answers use deterministic local result rendering by default. `--summary llm`
adds optional model polishing grounded in the returned rows. If polishing fails,
the local answer remains available. Token counts come from provider usage.
Estimated cost is shown only for models in the local price table; other model
prices remain `unknown`/`null` rather than being guessed.

## Reviewed memory

Successful runtime records are appended as `unverified`. They do not enter
retrieval until a human approves them, and approved records are reused only when
their `database_id` and live schema fingerprint match. Approval is an append-only
review event bound to a digest of the original record; editing approved content
invalidates that approval. Legacy records without the required scope and audit
data remain unverified.

```bash
uv run sqlwhisper memory list --context data/chinook/context.json
uv run sqlwhisper memory approve RECORD_ID --context data/chinook/context.json
uv run sqlwhisper memory reject RECORD_ID --context data/chinook/context.json
```

Review commands do not require an API key. Approval revalidates the stored SQL
against the current schema. Evaluation ignores the live learning file; only an
explicit immutable `--memory-snapshot FILE` may supply reviewed memory. A valid
snapshot is a complete copy of the JSONL audit stream, including review events.

## Evaluation

The default e-commerce and Chinook sets each contain 40 questions (20
Chinese/English pairs). Gold SQL is self-checked before API calls. Predictions
are rescored from the model's original `raw_sql`, without the runtime's added
`LIMIT`, under a
10,000-row evaluation cap. A truncated prediction never passes. Result rows use
multiset comparison, with order enforced only when the case requires it. Agent
modes must also finish successfully; a correct last SQL from a failed run does
not earn EX credit.

```bash
uv run sqlwhisper eval --dry-run
uv run --extra langgraph sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes workflow agent langgraph \
  --summary local \
  --tag chinook-all-modes
```

Every live run gets a unique `eval/runs/<run-id>/` directory. `results.jsonl` is
appended and flushed after each case; `metadata.json` tracks input hashes,
sanitized configuration, models, progress, and interruption state;
`comparison.json` contains per-mode metrics and per-question statuses, schema
recall, repairs, model calls, and tool calls. Per-result artifacts retain both
the model's `raw_sql` and the validated SQL that was actually executed. A
completed run also writes `report.md`, including per-mode and per-question
comparison tables.
Keyboard interruption or quota exhaustion preserves incremental results and an
interrupted metadata/comparison artifact. `--out PATH` remains a compatibility
copy and is published only after completion.

Metrics include execution accuracy (EX), executable rate, schema recall, repair
rates, model/tool calls, tokens, latency, and cost when pricing is known. See
[`docs/experiments.md`](docs/experiments.md) for three controlled comparisons.

## Safety and project map

Generated SQL is treated as untrusted input. `sqlglot` enforces one read-only
query and validates identifiers; SQLite opens with `mode=ro`, applies an
authorizer, enforces a timeout, and caps rows. These layers remain active in all
three modes.

```text
src/text2sql_agent/  workflow, agents, tools, context, validation and providers
data/                e-commerce context plus the pinned Chinook fixture/context
eval/                bilingual sets and reproducible evaluator
scripts/             deterministic database builders
research/            dated external research and local design interpretation
docs/experiments.md  controlled experiment commands
PLAN.md              current scope, architecture and decisions
tests/               offline regression suite
```

Evaluation also freezes seed examples to `few_shot.jsonl` inside the run directory.
It excludes every scenario present in the full selected test set, including its
translations, even when `--limit` selects fewer questions. `few_shot_filter` in
metadata records excluded rows and scenario IDs. This removes two legacy
e-commerce overlaps without changing the original questions or normal `ask`
examples. Custom datasets should assign consistent `scenario_id` values too.

## Offline verification

```bash
uv run --extra langgraph pytest -q -m "not api"
uv run sqlwhisper eval --dry-run
uv run sqlwhisper eval --dry-run \
  --context data/chinook/context.json --eval-set eval/chinook_questions.jsonl
```

Build Chinook first using the setup command above. Tests use scripted providers
and temporary SQLite databases; they do not require API keys. The LangGraph extra
includes actual graph execution in the equivalence tests. Live evaluations must
be run explicitly and are separate from these checks.

## License

[MIT](LICENSE)
