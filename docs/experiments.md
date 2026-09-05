# Controlled experiments

These protocols compare one variable at a time on the paired Chinook set. They
make real provider calls unless `--dry-run` is present. Fix the provider and model
names in `.env`, build Chinook once, and keep that file unchanged across runs:

```bash
uv run python scripts/setup_chinook.py
uv run --extra langgraph sqlwhisper eval --dry-run \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl
```

The repository does not claim live-model accuracy from these protocols. Report
results from the generated artifacts, including model names, input hashes and Git
revision in `metadata.json`.

## 1. Orchestration mode

Hold context, questions, model, values and local summarization fixed; compare the
fixed workflow, native tool loop and StateGraph loop in one run:

```bash
uv run --extra langgraph sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes workflow agent langgraph \
  --summary local \
  --tag orchestration
```

Inspect `comparison.json` for per-mode EX, executable rate, schema recall, repair,
model/tool calls, tokens, latency and known cost. Its `per_question` rows align
status, schema recall, repairs and calls for each mode. `results.jsonl` retains
both model `raw_sql` and the SQL actually validated/executed; `report.md` includes
per-mode and per-question tables for failure analysis.

## 2. Value search

Run the native Agent twice. The second command changes only tool availability by
removing `search_values`:

```bash
uv run sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes agent \
  --summary local \
  --tag values-on

uv run sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes agent \
  --no-values \
  --summary local \
  --tag values-off
```

Match the two unique run directories by tag and compare their `comparison.json`
files. Check value-sensitive question IDs in `results.jsonl`; do not infer a
benefit from aggregate EX alone.

## 3. Reviewed memory snapshot

First generate and review candidate memory outside evaluation. Replace `RECORD_ID`
with IDs returned by `memory list`:

```bash
uv run sqlwhisper ask "Which genres have the most tracks?" \
  --context data/chinook/context.json --mode agent
uv run sqlwhisper memory list --context data/chinook/context.json
uv run sqlwhisper memory approve RECORD_ID --context data/chinook/context.json
# Reject unsuitable candidates instead:
uv run sqlwhisper memory reject RECORD_ID --context data/chinook/context.json
```

Treat this candidate as a separate `memory-ch-01` scenario. It is not one of the
`ch-s01`–`ch-s20` evaluation scenarios. Before freezing any real snapshot, inspect
every approved record and exclude the same evaluation scenario, its paraphrase,
and its Chinese/English translation; matching IDs alone is insufficient.

Freeze the complete reviewed audit stream, then run the no-memory control and
snapshot treatment. Evaluation never reads the live learning file implicitly.

```bash
mkdir -p eval/local-snapshots
cp data/chinook/learnings.jsonl eval/local-snapshots/chinook-reviewed.jsonl
chmod a-w eval/local-snapshots/chinook-reviewed.jsonl

uv run sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes agent \
  --summary local \
  --tag memory-off

uv run sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes agent \
  --memory-snapshot eval/local-snapshots/chinook-reviewed.jsonl \
  --summary local \
  --tag memory-snapshot
```

The snapshot must include original records and their digest-bound review events;
hand-editing an approved record invalidates approval. Only approved records that
also match Chinook's database ID and schema fingerprint can enter retrieval. The
treatment run copies the supplied snapshot into its unique run directory, makes
the copy read-only, and records source and frozen hashes. Compare per-mode
artifacts and inspect which questions retrieved memory before attributing any
change to the snapshot.

## Run artifacts and interruptions

Each live command writes `eval/runs/<run-id>/metadata.json`, incrementally flushed
`results.jsonl`, and `comparison.json`; completed runs add `report.md`. An Agent
must successfully finish the run to earn EX, even if its last submitted SQL is
correct. An interrupted or quota-exhausted run keeps its completed rows and marks
metadata as interrupted. Do not combine partial and complete runs as if their
sample sizes matched.

Seed examples are frozen to the run's `few_shot.jsonl` after excluding scenarios
from the full evaluation set, regardless of `--limit`. Metadata records
`few_shot_filter` counts/IDs and hashes for both the source and frozen corpus.
Use consistent `scenario_id` values when adding translated or paraphrased tasks.
Live learning files are neither read nor written by evaluation, including during
input hashing; only an explicitly provided memory snapshot is read.
