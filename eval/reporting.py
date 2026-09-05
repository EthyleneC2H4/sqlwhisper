"""Result comparison, aggregate metrics, and evaluation report rendering."""

from __future__ import annotations

import math
import statistics
from collections import Counter
from dataclasses import dataclass, field

DIFFICULTIES = ("simple", "moderate", "challenging")
LANGS = ("zh", "en")


def canonical_cell(value) -> tuple[str, str | None]:
    """Return a typed, hashable result cell for exact result comparison."""
    if value is None:
        return ("null", None)
    if isinstance(value, bytes):
        return ("blob", value.hex())
    if isinstance(value, bool):
        return ("numeric", "1" if value else "0")
    if isinstance(value, int):
        return ("numeric", str(value))
    if isinstance(value, float):
        if math.isnan(value):
            return ("numeric", "nan")
        if math.isinf(value):
            return ("numeric", "inf" if value > 0 else "-inf")
        rounded = round(value, 10)
        if rounded == int(rounded):
            return ("numeric", str(int(rounded)))
        return ("numeric", f"{rounded:.10f}".rstrip("0").rstrip("."))
    return ("text", str(value))


def rows_equal(pred_rows, gold_rows, *, requires_order: bool) -> bool:
    pred = [tuple(canonical_cell(cell) for cell in row) for row in pred_rows]
    gold = [tuple(canonical_cell(cell) for cell in row) for row in gold_rows]
    return pred == gold if requires_order else Counter(pred) == Counter(gold)


@dataclass
class QuestionResult:
    # Original fields remain positional for users of the old evaluator API.
    id: str
    lang: str
    difficulty: str
    status: str
    attempts: int
    latency_s: float
    tokens: int
    cost_usd: float | None
    sql: str | None
    error: str | None
    detail: str
    mode: str = "workflow"
    run_id: str = ""
    row_index: int = 0
    question_index: int = 0
    scenario_id: str | None = None
    executable: bool = False
    schema_recall: float | None = None
    initial_exact: bool | None = None
    repairs: int = 0
    final_repair: bool = False
    calls: int = 0
    tool_calls: int = 0
    raw_sql: str | None = None
    executed_sql: str | None = None
    limit_applied: bool = False
    result_truncated: bool = False
    stop_reason: str | None = None
    trace: list[dict] = field(default_factory=list)
    question_sha256: str = ""


def _bucket(results: list[QuestionResult]) -> dict:
    count = len(results)
    passed = sum(result.status == "exact_pass" for result in results)
    return {
        "n": count,
        "ex": round(100.0 * passed / count, 1) if count else 0.0,
    }


def _percentile(sorted_values: list[float], percentile: float) -> float:
    if not sorted_values:
        return 0.0
    position = (len(sorted_values) - 1) * percentile
    floor = int(position)
    ceiling = min(floor + 1, len(sorted_values) - 1)
    return (
        sorted_values[floor]
        + (sorted_values[ceiling] - sorted_values[floor]) * (position - floor)
    )


def compute_metrics(results: list[QuestionResult]) -> dict:
    count = len(results)
    passed = [result for result in results if result.status == "exact_pass"]
    executed = sum(
        result.executable
        or result.status in {"exact_pass", "wrong_result", "truncated"}
        for result in results
    )
    latencies = sorted(result.latency_s for result in results)
    recalls = [
        result.schema_recall
        for result in results
        if result.schema_recall is not None
    ]
    repaired = [result for result in results if result.repairs > 0]
    known_cost = all(result.cost_usd is not None for result in results)
    cost = (
        round(sum(float(result.cost_usd) for result in results), 4)
        if known_cost
        else None
    )
    return {
        "n": count,
        "ex_overall": round(100.0 * len(passed) / count, 1) if count else 0.0,
        "executable_rate": round(100.0 * executed / count, 1) if count else 0.0,
        "schema_recall": (
            round(100.0 * sum(recalls) / len(recalls), 1) if recalls else None
        ),
        "repair_rate": (
            round(100.0 * len(repaired) / count, 1) if count else 0.0
        ),
        "final_repair_success_rate": (
            round(
                100.0 * sum(result.final_repair for result in repaired) / len(repaired),
                1,
            )
            if repaired
            else 0.0
        ),
        "by_difficulty": {
            difficulty: _bucket(
                [result for result in results if result.difficulty == difficulty]
            )
            for difficulty in DIFFICULTIES
        },
        "by_lang": {
            lang: _bucket([result for result in results if result.lang == lang])
            for lang in LANGS
        },
        "avg_attempts": (
            round(sum(result.attempts for result in results) / count, 2)
            if count
            else 0.0
        ),
        "attempts_per_success": (
            round(sum(result.attempts for result in passed) / len(passed), 2)
            if passed
            else 0.0
        ),
        "total_calls": sum(result.calls for result in results),
        "avg_calls": (
            round(sum(result.calls for result in results) / count, 2)
            if count
            else 0.0
        ),
        "total_tool_calls": sum(result.tool_calls for result in results),
        "avg_tool_calls": (
            round(sum(result.tool_calls for result in results) / count, 2)
            if count
            else 0.0
        ),
        "p50_latency_s": (
            round(statistics.median(latencies), 2) if latencies else 0.0
        ),
        "p95_latency_s": round(_percentile(latencies, 0.95), 2),
        "total_tokens": sum(result.tokens for result in results),
        "cost_usd": cost,
    }


def build_comparison(results: list[QuestionResult], modes: list[str]) -> dict:
    mode_metrics = {
        mode: compute_metrics([result for result in results if result.mode == mode])
        for mode in modes
    }
    per_question: list[dict] = []
    for question_id in dict.fromkeys(result.id for result in results):
        rows = [result for result in results if result.id == question_id]
        per_question.append({
            "id": question_id,
            "scenario_id": next(
                (result.scenario_id for result in rows if result.scenario_id), None
            ),
            "statuses": {result.mode: result.status for result in rows},
            "schema_recall": {
                result.mode: result.schema_recall for result in rows
            },
            "repairs": {result.mode: result.repairs for result in rows},
            "calls": {result.mode: result.calls for result in rows},
            "tool_calls": {result.mode: result.tool_calls for result in rows},
        })
    return {"modes": mode_metrics, "per_question": per_question}


def render_markdown(results: list[QuestionResult], env: dict, metrics: dict) -> str:
    lines: list[str] = ["# Text2SQL 评测报告", ""]
    if env.get("tag"):
        lines[0] += f"（{env['tag']}）"
    lines += ["## 环境与配置", "", "| 项目 | 值 |", "|---|---|"]
    for key in (
        "date", "run_id", "git_revision", "main_model", "fast_model", "tag"
    ):
        if env.get(key):
            lines.append(f"| {key} | {env[key]} |")
    schema_recall = (
        f"{metrics['schema_recall']}%"
        if metrics.get("schema_recall") is not None
        else "unknown"
    )
    cost = (
        f"${metrics['cost_usd']}"
        if metrics.get("cost_usd") is not None
        else "unknown"
    )
    lines += [
        "", "## 总分面板", "", "| 指标 | 值 |", "|---|---|",
        f"| 题数 | {metrics['n']} |",
        f"| **EX（执行准确率）** | **{metrics['ex_overall']}%** |",
        f"| 可执行率 | {metrics['executable_rate']}% |",
        f"| Schema recall | {schema_recall} |",
        f"| Repair / final repair success | {metrics['repair_rate']}% / "
        f"{metrics['final_repair_success_rate']}% |",
        f"| 平均尝试 / 模型调用 / 工具调用 | {metrics['avg_attempts']} / "
        f"{metrics['avg_calls']} / {metrics['avg_tool_calls']} |",
        f"| P50 / P95 时延 | {metrics['p50_latency_s']}s / "
        f"{metrics['p95_latency_s']}s |",
        f"| 总 tokens | {metrics['total_tokens']} |",
        f"| 总成本 | {cost} |",
        "", "## 难度 × 语言交叉表", "",
        "| 难度 | zh n | zh EX% | en n | en EX% | 合计 EX% |",
        "|---|---|---|---|---|---|",
    ]
    for difficulty in DIFFICULTIES:
        bucket = metrics["by_difficulty"][difficulty]
        zh = _bucket([
            result for result in results
            if result.difficulty == difficulty and result.lang == "zh"
        ])
        en = _bucket([
            result for result in results
            if result.difficulty == difficulty and result.lang == "en"
        ])
        lines.append(
            f"| {difficulty} | {zh['n']} | {zh['ex']}% | {en['n']} | "
            f"{en['ex']}% | {bucket['ex']}% |"
        )
    lines += [
        "", "## Mode 对比", "",
        "| Mode | n | EX | 可执行率 | Schema recall | Repairs | "
        "Model calls | Tool calls | Tokens |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode in dict.fromkeys(result.mode for result in results):
        mode_metrics = compute_metrics([
            result for result in results if result.mode == mode
        ])
        recall = (
            f"{mode_metrics['schema_recall']}%"
            if mode_metrics["schema_recall"] is not None
            else "unknown"
        )
        lines.append(
            f"| {mode} | {mode_metrics['n']} | {mode_metrics['ex_overall']}% | "
            f"{mode_metrics['executable_rate']}% | {recall} | "
            f"{mode_metrics['repair_rate']}% | {mode_metrics['total_calls']} | "
            f"{mode_metrics['total_tool_calls']} | {mode_metrics['total_tokens']} |"
        )
    lines += [
        "", "## 逐题状态", "",
        "| ID | Mode | Status | Schema recall | Repairs | Model / tool calls |",
        "|---|---|---|---:|---:|---:|",
    ]
    for result in results:
        recall = (
            f"{round(100.0 * result.schema_recall, 1)}%"
            if result.schema_recall is not None
            else "unknown"
        )
        lines.append(
            f"| {result.id} | {result.mode} | {result.status} | {recall} | "
            f"{result.repairs} | {result.calls} / {result.tool_calls} |"
        )
    lines += ["", "## 失败案例剖析", ""]
    failures = [result for result in results if result.status != "exact_pass"]
    if not failures:
        lines.append("_全部通过，无失败案例。_")
    for result in failures:
        lines += [
            f"### {result.id} [{result.mode}] — {result.status}",
            f"- 语言/难度：{result.lang} / {result.difficulty}"
            f"（尝试 {result.attempts} 次）",
            f"- 轨迹：{result.detail or '-'}",
            f"- 原始 SQL：`{(result.raw_sql or '-').strip()}`",
            f"- 实际执行 SQL：`{(result.executed_sql or result.sql or '-').strip()}`",
            f"- 错误：{result.error or '-'}", "",
        ]
    lines += ["## 结论与改进项", ""]
    by_status: dict[str, list[str]] = {}
    for result in failures:
        by_status.setdefault(result.status, []).append(
            f"{result.id}[{result.mode}]"
        )
    if not failures:
        lines.append("- 当前集合全对：可提升 gold 难度或扩充题目。")
    else:
        for status, ids in sorted(by_status.items()):
            lines.append(f"- [{status}] 共 {len(ids)} 条：{', '.join(ids)}")
    lines.append("")
    return "\n".join(lines)
