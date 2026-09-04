"""Eval runner: multiset execution accuracy against verified gold SQL.

Protocol (research/02): compare RESULT SETS, never strings; multiset
semantics unless the question demands order; floats canonicalized; gold
SQL self-checked first (an authoring bug fails the whole run); model
version + config recorded into every report.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from text2sql_agent.config import AgentConfig, has_provider_key
from text2sql_agent.executor import ExecutionFailure, ReadOnlyExecutor
from text2sql_agent.llm import QuotaExhaustedError
from text2sql_agent.pipeline import Text2SQLPipeline
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import ValidationError, validate_sql

ROOT = Path(__file__).resolve().parents[1]
DIFFICULTIES = ("simple", "moderate", "challenging")
LANGS = ("zh", "en")


# ------------------------------------------------------------- comparison
def canonical_cell(v) -> tuple[str, str | None]:
    """Return a typed, hashable result cell for exact result comparison."""
    if v is None:
        return ("null", None)
    if isinstance(v, bool):                     # sqlite has no real booleans
        return ("numeric", "1" if v else "0")
    if isinstance(v, int):
        return ("numeric", str(v))
    if isinstance(v, float):
        if math.isnan(v):
            return ("numeric", "nan")
        if math.isinf(v):
            return ("numeric", "inf" if v > 0 else "-inf")
        r = round(v, 10)
        if r == int(r):
            return ("numeric", str(int(r)))
        return ("numeric", f"{r:.10f}".rstrip("0").rstrip("."))
    return ("text", str(v))


def rows_equal(pred_rows, gold_rows, *, requires_order: bool) -> bool:
    from collections import Counter
    p = [tuple(canonical_cell(c) for c in row) for row in pred_rows]
    g = [tuple(canonical_cell(c) for c in row) for row in gold_rows]
    if requires_order:
        return p == g
    return Counter(p) == Counter(g)


# ----------------------------------------------------------------- report
@dataclass
class QuestionResult:
    id: str
    lang: str
    difficulty: str
    status: str          # exact_pass | wrong_result | execution_failed | validation_failed
    attempts: int
    latency_s: float
    tokens: int
    cost_usd: float
    sql: str | None
    error: str | None
    detail: str


def _bucket(results: list[QuestionResult]) -> dict:
    n = len(results)
    passed = sum(r.status == "exact_pass" for r in results)
    return {"n": n, "ex": round(100.0 * passed / n, 1) if n else 0.0}


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def compute_metrics(results: list[QuestionResult]) -> dict:
    n = len(results)
    passed = [r for r in results if r.status == "exact_pass"]
    executed = sum(r.status in ("exact_pass", "wrong_result") for r in results)
    latencies = sorted(r.latency_s for r in results)
    return {
        "n": n,
        "ex_overall": round(100.0 * len(passed) / n, 1) if n else 0.0,
        "executable_rate": round(100.0 * executed / n, 1) if n else 0.0,
        "by_difficulty": {d: _bucket([r for r in results if r.difficulty == d])
                          for d in DIFFICULTIES},
        "by_lang": {lang: _bucket([r for r in results if r.lang == lang])
                    for lang in LANGS},
        "avg_attempts": round(sum(r.attempts for r in results) / n, 2) if n else 0.0,
        "attempts_per_success": (round(sum(r.attempts for r in passed) / len(passed), 2)
                                 if passed else 0.0),
        "p50_latency_s": round(statistics.median(latencies), 2) if latencies else 0.0,
        "p95_latency_s": round(_percentile(latencies, 0.95), 2),
        "total_tokens": sum(r.tokens for r in results),
        "cost_usd": round(sum(r.cost_usd for r in results), 4),
    }


def render_markdown(results: list[QuestionResult], env: dict, metrics: dict) -> str:
    L: list[str] = ["# Text2SQL 基线评测报告", ""]
    if env.get("tag"):
        L[0] += f"（{env['tag']}）"

    L += ["## 环境与配置", "", "| 项目 | 值 |", "|---|---|"]
    for k in ("date", "main_model", "fast_model", "tag"):
        if env.get(k):
            L.append(f"| {k} | {env[k]} |")

    L += [
        "", "## 总分面板", "",
        "| 指标 | 值 |", "|---|---|",
        f"| 题数 | {metrics['n']} |",
        f"| **EX（执行准确率）** | **{metrics['ex_overall']}%** |",
        f"| 可执行率 | {metrics['executable_rate']}% |",
        f"| 平均尝试次数 | {metrics['avg_attempts']} |",
        f"| 成功题平均尝试次数 | {metrics['attempts_per_success']} |",
        f"| P50 / P95 时延 | {metrics['p50_latency_s']}s / {metrics['p95_latency_s']}s |",
        f"| 总 tokens | {metrics['total_tokens']} |",
        f"| 总成本 | ${metrics['cost_usd']} |",

        "", "## 难度 × 语言交叉表", "",
        "| 难度 | zh n | zh EX% | en n | en EX% | 合计 EX% |", "|---|---|---|---|---|---|",
    ]
    for d in DIFFICULTIES:
        b = metrics["by_difficulty"][d]
        zh = _bucket([r for r in results if r.difficulty == d and r.lang == "zh"])
        en = _bucket([r for r in results if r.difficulty == d and r.lang == "en"])
        L.append(f"| {d} | {zh['n']} | {zh['ex']}% | {en['n']} | {en['ex']}% | {b['ex']}% |")

    L += ["", "## 失败案例剖析", ""]
    failures = [r for r in results if r.status != "exact_pass"]
    if not failures:
        L.append("_全部通过，无失败案例。_")
    for r in failures:
        L += [
            f"### {r.id} — {r.status}",
            f"- 语言/难度：{r.lang} / {r.difficulty}（尝试 {r.attempts} 次）",
            f"- 轨迹：{r.detail or '-'}",
            f"- 最终 SQL：`{(r.sql or '-').strip()}`",
            f"- 错误：{r.error or '-'}",
            "",
        ]

    L += ["## 结论与改进项", ""]
    by_status: dict[str, list[str]] = {}
    for r in failures:
        by_status.setdefault(r.status, []).append(r.id)
    if not failures:
        L.append("- 当前集合全对：可提升 gold 难度或扩充题目。")
    else:
        for status, ids in sorted(by_status.items()):
            L.append(f"- [{status}] 共 {len(ids)} 题：{', '.join(ids)}")
    L.append("")
    return "\n".join(L)


# -------------------------------------------------------------------- main
def _load_questions(path: Path, limit: int | None) -> list[dict]:
    questions = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            questions.append(json.loads(line))
    return questions[:limit] if limit else questions


REQUIRED_KEYS = ("id", "lang", "difficulty", "question", "gold_sql",
                 "requires_order")


def _question_bugs(questions: list[dict]) -> list[str]:
    """Structural authoring checks run BEFORE any API spend."""
    bugs: list[str] = []
    seen: set[str] = set()
    for q in questions:
        for key in REQUIRED_KEYS:
            if key not in q:
                bugs.append(f"AUTHORING BUG [{q.get('id', '?')}]: "
                            f"missing required key '{key}'")
        qid = str(q.get("id"))
        if qid in seen:
            bugs.append(f"AUTHORING BUG [{qid}]: duplicate question id "
                        f"(later gold silently wins -- refusing to run)")
        seen.add(qid)
        if q.get("lang") not in LANGS:
            bugs.append(f"AUTHORING BUG [{qid}]: unknown lang {q.get('lang')!r} "
                        f"(would vanish from by_lang buckets)")
        if q.get("difficulty") not in DIFFICULTIES:
            bugs.append(f"AUTHORING BUG [{qid}]: unknown difficulty "
                        f"{q.get('difficulty')!r}")
    return bugs


def _gold_outputs(questions, catalog, executor):
    """Execute every gold once; returns {id: rows}. Authoring bugs fail fast."""
    bugs = []
    out = {}
    for q in questions:
        try:
            parsed = validate_sql(q["gold_sql"], catalog, always_limit=False)
            out[q["id"]] = executor.execute(parsed.sql).rows
        except (ValidationError, ExecutionFailure) as exc:
            bugs.append(f"AUTHORING BUG [{q['id']}]: {exc}")
    return out, bugs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="text2sql eval",
                                     description="Run the Text2SQL eval set.")
    parser.add_argument("--eval-set", default="eval/questions.jsonl")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--tag", default="")
    parser.add_argument("--dry-run", action="store_true",
                        help="gold self-check only; no API calls")
    parser.add_argument("--pace-s", type=float, default=0.0,
                        help="seconds to sleep between questions (free-tier "
                             "RPM quotas need pacing, e.g. 10)")
    parser.add_argument("--out", default=None,
                        help="report path (default eval/EVALUATION.md)")
    args = parser.parse_args(argv)

    config = AgentConfig.load().model_copy(update={"enable_learning": False})
    db_path = config.db_path
    if not db_path.is_file():
        from text2sql_agent.sample_db import build_db
        print(f"[eval] 数据库不存在，正在生成 {db_path} ...")
        build_db(db_path)

    catalog = SchemaIntrospector(db_path, config.catalog_path).introspect()
    executor = ReadOnlyExecutor(db_path, max_rows=config.max_rows,
                                timeout_s=config.query_timeout_s)
    questions = _load_questions(Path(args.eval_set), args.limit)

    bugs = _question_bugs(questions)
    if bugs:
        print("\n".join(bugs))
        print(f"题目结构自检失败 {len(bugs)} 处 —— 先修复评测集再运行。")
        return 1

    gold_rows, bugs = _gold_outputs(questions, catalog, executor)
    if bugs:
        print("\n".join(bugs))
        print(f"gold 自检失败 {len(bugs)}/{len(questions)} —— 先修复评测集再运行。")
        return 1

    if args.dry_run:
        print(f"gold 自检通过：{len(gold_rows)}/{len(questions)} 条全部可执行。")
        return 0

    if not has_provider_key(config.provider):
        print("error: 未检测到 API 密钥（ANTHROPIC_API_KEY 或 OPENCODE_API_KEY）",
              file=sys.stderr)
        return 1

    est_calls = len(questions) * 2
    if config.provider == "opencode":
        cost_note = "免费档，预计成本 ≈ $0"
    else:
        # rough, cache-aware anthropic estimate
        est_cost = est_calls * (3500 * 5 + 700 * 25) / 1e6 * 0.6
        cost_note = f"预计成本 ≈ ${est_cost:.2f}（粗估）"
    pace_note = f" · 节奏 {args.pace_s}s/题" if args.pace_s else ""
    print(f"[eval] {len(questions)} 题 · 模型 {config.main_model} · "
          f"{cost_note}{pace_note}")

    pipeline = Text2SQLPipeline(config)
    pipeline._ensure_client()

    results: list[QuestionResult] = []
    for i, q in enumerate(questions, 1):
        before = pipeline._usage_snapshot()
        t0 = time.monotonic()
        try:
            run = pipeline.run(q["question"])
        except QuotaExhaustedError as exc:
            print(f"[eval] quota exhausted: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:                            # noqa: BLE001
            # one catastrophic question must not kill the whole suite;
            # still account for its real spend and keep the pace rhythm
            after = pipeline._usage_snapshot()
            results.append(QuestionResult(
                id=q["id"], lang=q["lang"], difficulty=q["difficulty"],
                status="execution_failed", attempts=0,
                latency_s=round(time.monotonic() - t0, 2),
                tokens=int(after.get("total_tokens", 0)
                           - before.get("total_tokens", 0)),
                cost_usd=after.get("cost_usd", 0.0) - before.get("cost_usd", 0.0),
                sql=None, error=str(exc)[:200],
                detail=f"unhandled: {type(exc).__name__}"))
            print(f"[{i:>2}/{len(questions)}] {q['id']:<14} crashed: {exc}")
            if args.pace_s and i < len(questions):
                time.sleep(args.pace_s)
            continue
        latency = time.monotonic() - t0
        after = pipeline._usage_snapshot()
        delta_tokens = after.get("total_tokens", 0) - before.get("total_tokens", 0)
        delta_cost = after.get("cost_usd", 0.0) - before.get("cost_usd", 0.0)

        detail = "; ".join(f"#{a.index} {a.outcome}" for a in run.attempts)
        if run.status == "success":
            ok = rows_equal(run.rows, gold_rows[q["id"]],
                            requires_order=q["requires_order"])
            status = "exact_pass" if ok else "wrong_result"
        elif run.attempts and run.attempts[-1].outcome == "validation_failed":
            status = "validation_failed"
        else:
            status = "execution_failed"
        results.append(QuestionResult(
            id=q["id"], lang=q["lang"], difficulty=q["difficulty"],
            status=status, attempts=run.total_attempts, latency_s=round(latency, 2),
            tokens=int(delta_tokens), cost_usd=delta_cost,
            sql=run.sql, error=(run.attempts[-1].detail[:200] if run.attempts else None),
            detail=detail))
        print(f"[{i:>2}/{len(questions)}] {q['id']:<14} {status:<18} "
              f"{run.total_attempts} 次 · {latency:.1f}s")
        if args.pace_s and i < len(questions):
            time.sleep(args.pace_s)          # stay under free-tier RPM quota

    metrics = compute_metrics(results)
    env = {"date": time.strftime("%Y-%m-%d %H:%M %Z"),
           "main_model": config.main_model, "fast_model": config.fast_model,
           "tag": args.tag}
    report = render_markdown(results, env, metrics)

    out_path = Path(args.out) if args.out else ROOT / "eval" / "EVALUATION.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    (out_path.parent / "results.jsonl").write_text(
        "\n".join(json.dumps(r.__dict__, ensure_ascii=False) for r in results) + "\n",
        encoding="utf-8")

    print(f"\nEX {metrics['ex_overall']}% · 可执行率 {metrics['executable_rate']}% · "
          f"成本 ${metrics['cost_usd']} → {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
