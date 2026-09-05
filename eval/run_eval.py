"""Trustworthy, resumable execution evaluation for Text2SQL runners.

Predictions are scored by validating and executing the model's original SQL.
Evaluation never trusts runner-returned rows or SQL with a host-added LIMIT.
Every invocation gets an immutable run directory whose JSONL is appended after
each row, so quota and keyboard interruptions retain useful partial evidence.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from eval.artifacts import (
    freeze_few_shot as _freeze_few_shot,
    freeze_memory_snapshot as _freeze_memory_snapshot,
    git_revision as _git_revision,
    input_hashes as _input_hashes,
    new_run_dir as _new_run_dir,
    prepare_eval_config as _prepare_eval_config,
    question_hash as _question_hash,
    record_json as _record_json,
    sanitized_config as _sanitized_config,
    write_json as _write_json,
)
from eval.reporting import (
    DIFFICULTIES,
    LANGS,
    QuestionResult,
    build_comparison,
    canonical_cell,
    compute_metrics,
    render_markdown,
    rows_equal,
)
from text2sql_agent.config import AgentConfig, has_provider_key
from text2sql_agent.executor import ExecutionFailure, ReadOnlyExecutor
from text2sql_agent.llm import QuotaExhaustedError
from text2sql_agent.pipeline import Text2SQLPipeline
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import ValidationError, validate_sql

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
ROOT = REPOSITORY_ROOT
EVAL_MAX_ROWS = 10_000
VALID_MODES = frozenset({"workflow", "agent", "langgraph"})


def _event_dict(event: Any) -> dict:
    if isinstance(event, dict):
        return event
    if dataclasses.is_dataclass(event):
        return dataclasses.asdict(event)
    if hasattr(event, "model_dump"):
        return event.model_dump(mode="json")
    return dict(vars(event)) if hasattr(event, "__dict__") else {}


def _attempt_value(attempt: Any, key: str, default=None):
    if isinstance(attempt, dict):
        return attempt.get(key, default)
    return getattr(attempt, key, default)


def _gold_tables(sql: str, catalog) -> set[str]:
    try:
        parsed = validate_sql(sql, catalog, always_limit=False,
                              max_rows=EVAL_MAX_ROWS)
        return {table.lower() for table in parsed.tables}
    except ValidationError:
        return set()


def _schema_recall(trace: list[dict], gold_sql: str, catalog) -> float | None:
    required = _gold_tables(gold_sql, catalog)
    if not required:
        return None
    supplied: set[str] = set()
    found_context = False
    for event in trace:
        if event.get("event") == "context":
            found_context = True
            supplied.update(str(name).lower() for name in event.get("tables", []))
        elif (event.get("event") == "tool"
              and event.get("tool") in {"get_schema", "search_context"}
              and event.get("outcome") == "success"):
            found_context = True
            supplied.update(str(name).lower() for name in event.get("tables", []))
    # Modern runs that skipped schema tools still belong in the denominator.
    # Only legacy results without observable events have unknown coverage.
    observed = found_context or any(event.get('event') in {'model', 'tool', 'error'} for event in trace)
    return len(required & supplied) / len(required) if observed else None


def _trace_tokens(trace: list[dict]) -> int:
    total = 0
    for event in trace:
        if event.get("event") != "model":
            continue
        usage = event.get("usage") or {}
        if usage.get("total_tokens") is not None:
            total += int(usage["total_tokens"])
        else:
            total += int(usage.get("input_tokens") or 0)
            total += int(usage.get("output_tokens") or 0)
    return total


def _first_submit_sql(trace: list[dict]) -> str | None:
    for event in trace:
        if event.get("event") != "tool" or event.get("tool") != "submit_sql":
            continue
        arguments = event.get("arguments")
        if isinstance(arguments, dict) and isinstance(arguments.get("sql"), str):
            return arguments["sql"]
    return None


def _execute_for_exact(sql: str, *, question: dict, gold_rows, catalog,
                       executor: ReadOnlyExecutor) -> tuple[bool | None, bool, str | None]:
    try:
        parsed = validate_sql(sql, catalog, always_limit=False, max_rows=EVAL_MAX_ROWS)
        execution = executor.execute(parsed.sql)
    except (ValidationError, ExecutionFailure) as exc:
        return None, False, str(exc)
    if execution.truncated:
        return False, True, "result exceeded the 10,000-row evaluation cap"
    return (rows_equal(execution.rows, gold_rows,
                       requires_order=bool(question["requires_order"])),
            False, None)


def score_prediction(run: Any, question: dict, gold_rows, *, catalog,
                     executor: ReadOnlyExecutor) -> QuestionResult:
    """Rescore a runner result from its unmodified SQL and public trace."""
    attempts = list(getattr(run, "attempts", []) or [])
    trace = [_event_dict(event) for event in (getattr(run, "trace", []) or [])]
    raw_sql = getattr(run, "raw_sql", None) or getattr(run, "sql", None)
    executed_sql = getattr(run, "sql", None)
    total_attempts = int(getattr(run, "total_attempts", len(attempts)) or len(attempts))
    repairs = max(total_attempts - 1, 0)
    detail = "; ".join(
        f"#{_attempt_value(a, 'index', i)} {_attempt_value(a, 'outcome', 'unknown')}"
        for i, a in enumerate(attempts, 1)
    )
    status = "execution_failed"
    executable = False
    truncated = False
    error: str | None = None
    if raw_sql:
        exact, truncated, error = _execute_for_exact(
            raw_sql, question=question, gold_rows=gold_rows,
            catalog=catalog, executor=executor,
        )
        if truncated:
            status, executable = "truncated", True
        elif exact is not None:
            executable = True
            status = "exact_pass" if exact else "wrong_result"
        else:
            try:
                validate_sql(raw_sql, catalog, always_limit=False, max_rows=EVAL_MAX_ROWS)
            except ValidationError:
                status = "validation_failed"
    elif attempts and _attempt_value(attempts[-1], "outcome") == "validation_failed":
        status = "validation_failed"
        error = str(_attempt_value(attempts[-1], "detail", ""))[:200] or None

    if getattr(run, "status", None) != "success" and executable:
        status = "execution_failed"
        if error is None:
            reason = getattr(run, "stop_reason", None) or "runner_failed"
            error = f"runner did not complete successfully: {reason}"

    initial_exact: bool | None = None
    if repairs and attempts:
        first_sql = _first_submit_sql(trace) or _attempt_value(attempts[0], "sql")
        if first_sql:
            initial_exact, _, _ = _execute_for_exact(
                first_sql, question=question, gold_rows=gold_rows,
                catalog=catalog, executor=executor,
            )
    calls = sum(event.get("event") == "model" for event in trace)
    tool_calls = sum(event.get("event") == "tool" for event in trace)
    if not calls:
        usage = getattr(run, "usage_snapshot", {}) or {}
        calls = int(usage.get("calls", usage.get("total_calls", 0)) or 0)
    return QuestionResult(
        id=str(question["id"]), lang=str(question["lang"]),
        difficulty=str(question["difficulty"]), status=status,
        attempts=total_attempts, latency_s=0.0, tokens=_trace_tokens(trace), cost_usd=None,
        sql=executed_sql, raw_sql=raw_sql, executed_sql=executed_sql,
        error=error, detail=detail,
        scenario_id=question.get("scenario_id"), executable=executable,
        schema_recall=_schema_recall(trace, question["gold_sql"], catalog),
        initial_exact=initial_exact, repairs=repairs,
        final_repair=bool(repairs and status == "exact_pass" and initial_exact is not True),
        calls=calls, tool_calls=tool_calls,
        limit_applied=bool(getattr(run, "limit_applied", False)),
        result_truncated=truncated, stop_reason=getattr(run, "stop_reason", None),
        trace=trace,
    )


def _load_questions(path: Path, limit: int | None) -> list[dict]:
    questions = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    return questions[:limit] if limit else questions


REQUIRED_KEYS = ("id", "lang", "difficulty", "question", "gold_sql", "requires_order")


def _question_bugs(questions: list[dict]) -> list[str]:
    bugs: list[str] = []
    seen: set[str] = set()
    for question in questions:
        for key in REQUIRED_KEYS:
            if key not in question:
                bugs.append(
                    f"AUTHORING BUG [{question.get('id', '?')}]: "
                    f"missing required key '{key}'"
                )
        qid = str(question.get("id"))
        if qid in seen:
            bugs.append(
                f"AUTHORING BUG [{qid}]: duplicate question id "
                "(later gold silently wins -- refusing to run)"
            )
        seen.add(qid)
        if question.get("lang") not in LANGS:
            bugs.append(f"AUTHORING BUG [{qid}]: unknown lang {question.get('lang')!r}")
        if question.get("difficulty") not in DIFFICULTIES:
            bugs.append(f"AUTHORING BUG [{qid}]: unknown difficulty {question.get('difficulty')!r}")
    return bugs


def _gold_outputs(questions, catalog, executor):
    bugs: list[str] = []
    outputs: dict[str, list[tuple]] = {}
    for question in questions:
        try:
            parsed = validate_sql(question["gold_sql"], catalog, always_limit=False,
                                  max_rows=EVAL_MAX_ROWS)
            result = executor.execute(parsed.sql)
            if result.truncated:
                raise ExecutionFailure("gold result exceeded the 10,000-row evaluation cap")
            outputs[question["id"]] = result.rows
        except (ValidationError, ExecutionFailure) as exc:
            bugs.append(f"AUTHORING BUG [{question['id']}]: {exc}")
    return outputs, bugs


def _normalize_modes(raw_modes: list[str]) -> list[str]:
    modes = [part.strip() for raw in raw_modes for part in raw.split(",") if part.strip()]
    return list(dict.fromkeys(modes)) or ["workflow"]


def _make_runner(config: AgentConfig, mode: str):
    if mode == "workflow":
        return Text2SQLPipeline(config)
    from text2sql_agent.runner import make_runner
    return make_runner(config, mode=mode)


def _usage_snapshot(runner) -> dict:
    method = getattr(runner, "_usage_snapshot", None)
    if callable(method):
        return method() or {}
    usage = getattr(runner, "usage", None)
    return usage.snapshot() if usage is not None and hasattr(usage, "snapshot") else {}


def _number_delta(after: dict, before: dict, *keys: str) -> int:
    for key in keys:
        if key in after or key in before:
            return int((after.get(key) or 0) - (before.get(key) or 0))
    return 0


def _cost_delta(after: dict, before: dict) -> float | None:
    if after.get("cost_usd") is None or before.get("cost_usd") is None:
        return None
    return float(after["cost_usd"]) - float(before["cost_usd"])


def _finish_interrupted(*, metadata: dict, run_dir: Path,
                        results: list[QuestionResult], modes: list[str],
                        reason: str, error: str | None = None) -> None:
    metadata.update({
        "status": "interrupted", "stop_reason": reason,
        "rows_completed": len(results),
        "finished_at": datetime.now(timezone.utc).isoformat(),
    })
    if error is not None:
        metadata["error"] = error
    _write_json(run_dir / "metadata.json", metadata)
    _write_json(run_dir / "comparison.json", build_comparison(results, modes))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="text2sql eval",
                                     description="Run the Text2SQL eval set.")
    parser.add_argument("--eval-set", default="eval/questions.jsonl")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--tag", default="")
    parser.add_argument("--dry-run", action="store_true", help="gold self-check only; no API calls")
    parser.add_argument("--pace-s", type=float, default=0.0)
    parser.add_argument("--out", default=None,
                        help="compatibility report path; published only after a complete run")
    parser.add_argument("--modes", nargs="+", default=["workflow"])
    parser.add_argument("--context", default=None)
    parser.add_argument("--no-values", action="store_true")
    parser.add_argument("--memory-snapshot", default=None)
    parser.add_argument("--summary", choices=("local", "llm"), default="local")
    args = parser.parse_args(argv)
    modes = _normalize_modes(args.modes)
    unknown_modes = sorted(set(modes) - VALID_MODES)
    if unknown_modes:
        print(
            f"error: unknown evaluation mode(s): {', '.join(unknown_modes)}; "
            f"choose from {', '.join(sorted(VALID_MODES))}",
            file=sys.stderr,
        )
        return 1

    try:
        config = _prepare_eval_config(
            AgentConfig.load(),
            context=args.context,
            memory_snapshot=args.memory_snapshot,
            no_values=args.no_values,
            summary=args.summary,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    db_path = config.db_path
    if not db_path.is_file():
        defaults = AgentConfig()
        demo_default = (
            args.context is None
            and config.context_path is None
            and config.database_id == defaults.database_id
            and db_path.resolve() == defaults.db_path.resolve()
        )
        if demo_default:
            from text2sql_agent.sample_db import build_db
            print(f"[eval] 数据库不存在，正在生成 {db_path} ...")
            build_db(db_path)
        else:
            print(f"error: database does not exist: {db_path}", file=sys.stderr)
            return 1

    catalog = SchemaIntrospector(db_path, config.catalog_path).introspect()
    executor = ReadOnlyExecutor(db_path, max_rows=EVAL_MAX_ROWS,
                                timeout_s=config.query_timeout_s)
    eval_path = Path(args.eval_set)
    full_questions = _load_questions(eval_path, None)
    questions = full_questions[:args.limit] if args.limit else full_questions
    bugs = _question_bugs(full_questions)
    if bugs:
        print("\n".join(bugs))
        print(f"题目结构自检失败 {len(bugs)} 处 —— 先修复评测集再运行。")
        return 1
    gold_rows, bugs = _gold_outputs(questions, catalog, executor)
    if bugs:
        print("\n".join(bugs))
        print(
            f"gold 自检失败 {len(bugs)}/{len(questions)} "
            "—— 先修复评测集再运行。"
        )
        return 1
    if args.dry_run:
        print(f"gold 自检通过：{len(gold_rows)}/{len(questions)} 条全部可执行。")
        return 0
    if not has_provider_key(config.provider):
        print("error: 未检测到所选 provider 的 API 密钥", file=sys.stderr)
        return 1

    out_path = Path(args.out) if args.out else None
    run_base = ((out_path.parent if out_path else ROOT / "eval") / "runs")
    run_id, run_dir = _new_run_dir(run_base)
    snapshot_source = config.memory_snapshot
    config, snapshot_source = _freeze_memory_snapshot(config, run_dir)
    eval_scenarios = {
        str(question["scenario_id"])
        for question in full_questions
        if question.get("scenario_id")
    }
    config, few_shot_source, few_shot_filter = _freeze_few_shot(
        config, run_dir, eval_scenarios,
    )
    revision = _git_revision(REPOSITORY_ROOT)
    input_hashes = _input_hashes(
        config, eval_path, snapshot_source, few_shot_source,
    )
    metadata = {
        "run_id": run_id, "status": "running", "stop_reason": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_revision": revision, "input_path": str(eval_path.resolve()),
        "input_sha256": input_hashes["eval_set"]["sha256"],
        "input_hashes": input_hashes,
        "few_shot_filter": few_shot_filter,
        "rows_expected": len(questions) * len(modes), "rows_completed": 0,
        "modes": modes,
        "models": {"provider": config.provider, "main": config.main_model,
                   "fast": config.fast_model},
        "config": _sanitized_config(config), "tag": args.tag,
    }
    _write_json(run_dir / "metadata.json", metadata)
    results: list[QuestionResult] = []
    results_path = run_dir / "results.jsonl"
    print(f"[eval] run {run_id} · {len(questions)} 题 × {len(modes)} mode(s)")

    with results_path.open("a", encoding="utf-8") as result_file:
        for mode in modes:
            metadata["current_mode"] = mode
            _write_json(run_dir / "metadata.json", metadata)
            try:
                runner = _make_runner(config, mode)
                ensure = getattr(runner, "_ensure_client", None)
                if callable(ensure):
                    ensure()
            except QuotaExhaustedError as exc:
                _finish_interrupted(metadata=metadata, run_dir=run_dir,
                                    results=results, modes=modes, reason="quota_exhausted")
                print(f"[eval] quota exhausted: {exc}", file=sys.stderr)
                return 2
            except KeyboardInterrupt:
                _finish_interrupted(metadata=metadata, run_dir=run_dir,
                                    results=results, modes=modes, reason="keyboard_interrupt")
                print("[eval] interrupted", file=sys.stderr)
                return 130
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                _finish_interrupted(
                    metadata=metadata, run_dir=run_dir, results=results,
                    modes=modes, reason="runner_initialization_failed",
                    error=detail,
                )
                print(f"[eval] runner initialization failed: {exc}", file=sys.stderr)
                return 1

            for question_index, question in enumerate(questions, 1):
                metadata.update({"current_mode": mode,
                                 "current_question_id": question["id"]})
                _write_json(run_dir / "metadata.json", metadata)
                before = _usage_snapshot(runner)
                started = time.monotonic()
                try:
                    run = runner.run(question["question"])
                    elapsed = time.monotonic() - started
                    after = _usage_snapshot(runner)
                    result = score_prediction(
                        run, question, gold_rows[question["id"]],
                        catalog=catalog, executor=executor,
                    )
                    result.latency_s = round(elapsed, 3)
                    usage_tokens = _number_delta(after, before, "total_tokens", "tokens")
                    if usage_tokens:
                        result.tokens = usage_tokens
                    result.cost_usd = _cost_delta(after, before)
                    if result.calls == 0:
                        result.calls = _number_delta(after, before, "calls", "total_calls")
                except QuotaExhaustedError as exc:
                    _finish_interrupted(metadata=metadata, run_dir=run_dir,
                                        results=results, modes=modes, reason="quota_exhausted")
                    print(f"[eval] quota exhausted: {exc}", file=sys.stderr)
                    return 2
                except KeyboardInterrupt:
                    _finish_interrupted(metadata=metadata, run_dir=run_dir,
                                        results=results, modes=modes, reason="keyboard_interrupt")
                    print("[eval] interrupted", file=sys.stderr)
                    return 130
                except Exception as exc:
                    elapsed = time.monotonic() - started
                    after = _usage_snapshot(runner)
                    result = QuestionResult(
                        id=question["id"], lang=question["lang"], difficulty=question["difficulty"],
                        status="execution_failed", attempts=0, latency_s=round(elapsed, 3),
                        tokens=_number_delta(after, before, "total_tokens", "tokens"),
                        cost_usd=_cost_delta(after, before), sql=None,
                        error=str(exc)[:200], detail=f"unhandled: {type(exc).__name__}",
                        scenario_id=question.get("scenario_id"),
                        calls=_number_delta(after, before, "calls", "total_calls"),
                    )

                result.mode = mode
                result.run_id = run_id
                result.row_index = len(results) + 1
                result.question_index = question_index
                result.question_sha256 = _question_hash(question)
                results.append(result)
                result_file.write(_record_json(result) + "\n")
                result_file.flush()
                metadata["rows_completed"] = len(results)
                _write_json(run_dir / "metadata.json", metadata)
                print(f"[{len(results):>3}/{len(questions) * len(modes)}] {mode:<9} "
                      f"{question['id']:<14} {result.status:<18} "
                      f"{result.attempts} 次 · {result.latency_s:.1f}s")
                if args.pace_s and result.row_index < len(questions) * len(modes):
                    try:
                        time.sleep(args.pace_s)
                    except KeyboardInterrupt:
                        _finish_interrupted(
                            metadata=metadata, run_dir=run_dir, results=results,
                            modes=modes, reason="keyboard_interrupt",
                        )
                        print("[eval] interrupted", file=sys.stderr)
                        return 130

    metrics = compute_metrics(results)
    _write_json(run_dir / "comparison.json", build_comparison(results, modes))
    env = {"date": time.strftime("%Y-%m-%d %H:%M %Z"), "run_id": run_id,
           "git_revision": revision, "main_model": config.main_model,
           "fast_model": config.fast_model, "tag": args.tag}
    report = render_markdown(results, env, metrics)
    report_path = run_dir / "report.md"
    report_path.write_text(report, encoding="utf-8")
    metadata.update({"status": "completed", "stop_reason": "finished",
                     "rows_completed": len(results),
                     "finished_at": datetime.now(timezone.utc).isoformat()})
    _write_json(run_dir / "metadata.json", metadata)

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        (out_path.parent / "results.jsonl").write_text(
            "".join(_record_json(result) + "\n" for result in results), encoding="utf-8")
    cost = f"${metrics['cost_usd']}" if metrics["cost_usd"] is not None else "unknown"
    print(f"\nEX {metrics['ex_overall']}% · 可执行率 {metrics['executable_rate']}% · "
          f"成本 {cost} → {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
