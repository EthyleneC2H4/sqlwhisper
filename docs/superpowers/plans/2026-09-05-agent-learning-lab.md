# sqlwhisper Agent learning lab implementation plan

Approved in the conversation on 2026-09-05. Goal: retain the SQLite workflow and add comparable native-tool and optional LangGraph agents, trustworthy evaluation, scoped context and reviewed memory.

## Constraints and decisions

- Python >=3.10, SQLite, local CLI. Keep validator and read-only executor protections.
- Default mode workflow, deterministic answers. No web service, multi-dialect, multi-agent product, chat history, or persistent graph checkpoints.
- Agent limits: 8 model decisions, 12 tools, 3 SQL submissions, 120 seconds including retries. Schema budget 12,000 characters; top 3 lexical seed tables plus shortest necessary FK paths.
- Evaluation reads original model SQL with no host-added LIMIT, capped at 10,000 rows. Truncation never passes. Unknown model prices remain unknown.
- Context manifest fields: database_id, db_path, catalog_path, glossary_path, few_shot_path, learnings_path. Relative paths resolve against manifest directory. Optional sidecars may be absent.
- Existing seed corpus is trusted. Runtime records require approved review, matching database_id and schema_fingerprint; legacy records are unverified. Evaluation disables live memory; an explicit immutable snapshot is allowed.
- CLI additions: ask --mode/--context/--trace/--no-values/--summary; eval --modes/--context/--no-values/--memory-snapshot/--summary; memory list/approve/reject.

## Task 1: Reliable evaluation

Owner: evaluation worker. Files: eval/run_eval.py, tests/test_eval_compare.py, new tests/test_eval_runs.py. Add truncation checks, raw SQL rescoring, unique run directories, incremental records and interrupted metadata. Preserve explicit --out report compatibility without overwriting old reports on interruption. Add mode comparisons and EX/executable/schema recall/repair/calls/tokens/latency metrics. Metadata includes git revision, sanitized config, models and input SHA256. Memory disabled unless snapshot supplied. Shared interfaces: runner.make_runner(config, mode), context.resolve_context(config, manifest), PipelineResult.raw_sql/mode/run_id/stop_reason/trace/limit_applied. Tests may use fake providers and temporary SQLite; never real APIs.

## Task 2: Native tool-call providers

Owner: provider worker. Files: src/text2sql_agent/llm.py, new src/text2sql_agent/tool_protocol.py, tests/test_llm.py, tests/test_opencode.py, new tests/test_tool_protocol.py. Add ToolCall(id, name, arguments), ToolResponse(calls, message), both dataclasses. arguments accepts dict or raw malformed JSON string for runtime error handling; message is normalized replayable assistant message. Clients expose generate_tools(model, system, messages, tools, max_tokens=2048, timeout_s=120)->ToolResponse. tools is provider-neutral list of {name, description, parameters}. Normalized messages: user text; assistant ToolResponse.message; tool {role:tool, tool_call_id, name, content:JSON string}. Preserve provider-specific opaque content needed for replay without exposing reasoning in public traces. Handle no-tool/unsupported/malformed/errors clearly; ledger usage. Bound retries by remaining timeout (SDK retry disabled on this path). Make unknown cost nullable, retain known estimated costs. Existing JSON/text generation API remains compatible.

## Task 3: Chinook learning dataset

Owner: dataset worker. Files: data/chinook/*, eval/chinook_questions.jsonl, scripts/setup_chinook.py, tests/test_chinook.py. Fetch and pin official lerocha/chinook-database SQLite SQL source with hash/license provenance, deterministic local setup without network in tests. Exactly 20 distinct scenarios with paired zh/en questions (40 rows); scenario_id, id/lang/difficulty/question/gold_sql/requires_order/features and parallel_to. Include joins, NULL, values, date/aggregation/window/subquery cases. Separate few-shot scenarios; no exact scenario leakage. Manifest uses fields above, database_id=chinook, db_path=chinook.db, remaining files beside manifest. Validate all gold and hand-check expected outputs where practical.

## Task 4: Shared context, workflow and reviewed memory

Owner: controller. Add context service, schema fingerprint, metadata-only discovery and bounded linking. Implement audited memory review commands and snapshot retrieval. Workflow consumes shared context/SQL service, records raw SQL and traces, defaults to local answers; keep dependency injection and existing result fields.

## Task 5: Agent runtime and graph

Owner: controller. Tools list_tables/get_schema/search_context/search_values/submit_sql/finish. Shared dispatch enforces validation, policy, result references, parameter bounds and budgets. Native loop and StateGraph share step functions and prompts. No-execute disables value search and submit_sql validates only. Fake response sequences test exploration, repairs, malformed tools, repetition, quota/deadline exhaustion and native/graph equivalence. LangGraph installed as optional extra only.

## Task 6: CLI, experiments, docs and final review

Owner: controller. CLI mode/context/trace/memory and evaluation argument forwarding. Preserve console aliases and public pipeline API. Add documented reproducible orchestration, values and memory experiments. Update research sources vs design-default distinctions. Run all offline regressions, both CLI context gold checks, actual LangGraph scripted comparison, packaging and independent review. Live model accuracy is not claimed without explicit API runs.

## Progress

- Baseline: 179 offline tests pass at c404f97.
- Work proceeds on codex/agent-learning-lab in the existing clean checkout to keep the user's workspace and environment directly reviewable.
- Shared interface preflight: evaluation consumes controller runner/context/result; providers produce ToolResponse consumed by runtime; dataset produces manifest consumed by context and eval. File ownership does not overlap.
- All six tasks are internally consistent; API gaps are resolved by the contracts above.
- Tasks 1–6 are implemented: shared services, native provider tool calls, hand-written and optional graph runtimes, CLI, audited memory, paired Chinook data, independent scoring, reports and experiment documentation.
- Evaluation helpers are split into `eval/artifacts.py` and `eval/reporting.py`; reports retain original and executed SQL and distinguish model/tool calls. Unknown prices remain null.
- Review hardening binds approval events to record content, bounds context/memory reads, and applies a cancellable wall-clock deadline to native tool requests.
- Validation uses real temporary SQLite databases and scripted providers. Both repository gold sets pass 40/40 self-checks. A clean base installation imports without LangGraph; wheel and sdist builds succeed. No live model accuracy measurement has been performed.
- Both datasets now have stable bilingual scenario IDs. Each evaluation freezes seed examples after excluding all test scenarios, including outside a `--limit` subset; manifest resolution preserves that snapshot. Disabled live memory is not opened even for provenance hashing.
- Final regression: **270 passed** in the working checkout and in a clean source copy without `.env`, `.git`, or generated database files. Source compilation, `git diff --check`, wheel/sdist build, and both 40/40 gold self-checks pass. Base installation imports without LangGraph.
- Independent review cleared the core implementation, schema-recall denominator, typed BLOB comparison, SQL-validation deadline deduction and final scenario snapshot integration. All six implementation tasks and required offline checks are complete. The implementation branch is `codex/agent-learning-lab`; Git history and its pull request record publication status.
