# Chinook dataset

This directory contains the context sidecars and an offline, compressed copy of
the official SQLite creation script from
[`lerocha/chinook-database`](https://github.com/lerocha/chinook-database).
`provenance.json` pins the upstream commit and SHA-256 hashes for the source,
compressed fixture, and license.

Build the local database without network access:

```bash
.venv/bin/python scripts/setup_chinook.py
```

The command creates `data/chinook/chinook.db`. It refuses to replace an existing
file unless `--force` is supplied; replacement is atomic after SQLite integrity
and foreign-key checks. The generated database is intentionally not source data
and should remain uncommitted.

Use `data/chinook/context.json` as the context manifest and
`eval/chinook_questions.jsonl` as the paired Chinese/English evaluation set.
The few-shot records use separate scenario IDs and questions from the evaluation
scenarios.
