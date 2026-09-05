"""Answer summarization: turn the executed result into a natural answer.

The default renderer displays observed rows deterministically. The optional
model summarizer is prompted to stay grounded in those rows; its factual
accuracy is not guaranteed by the prompt.
"""

from __future__ import annotations

import re

from .config import AgentConfig
from .executor import ExecResult
from .llm import ClaudeClient

_CJK_RE = re.compile(r"[一-鿿]")
MAX_DISPLAY_ROWS = 20


def validated_answer(question: str, sql: str) -> str:
    return (f"SQL 已生成并通过静态校验（未执行）：\n{sql}" if detect_language(question) == 'zh'
            else f"SQL generated and statically validated (not executed):\n{sql}")


class LocalAnswerSummarizer:
    """Deterministic default: show observed data without another model call."""
    def __init__(self, config):
        self.config = config

    def summarize(self, *, question: str, exec_result: ExecResult, sql: str) -> str:
        zh = detect_language(question) == 'zh'
        head = (f'查询返回 {exec_result.row_count} 行。' if zh
                else f'The query returned {exec_result.row_count} row(s).')
        if exec_result.empty:
            return head + ('没有匹配的数据。' if zh else ' No matching data.')
        if exec_result.truncated or exec_result.row_count >= self.config.max_rows:
            head += ('结果受行数上限限制。' if zh else ' A row limit applies to this result.')
        if len(exec_result.rows) > MAX_DISPLAY_ROWS:
            head += (f'以下展示前 {MAX_DISPLAY_ROWS} 行。' if zh
                     else f' Showing the first {MAX_DISPLAY_ROWS} rows.')
        return head + '\n' + _render_table(exec_result)


def detect_language(text: str) -> str:
    """CJK ratio >= 0.3 -> 'zh', else 'en'."""
    if not text:
        return "en"
    cjk = len(_CJK_RE.findall(text))
    return "zh" if cjk / max(len(text), 1) >= 0.3 else "en"


def _render_table(result: ExecResult, limit: int = MAX_DISPLAY_ROWS) -> str:
    shown = result.rows[:limit]
    lines = [" | ".join(result.columns)]
    lines.append("-" * max(len(lines[0]), 8))
    for row in shown:
        lines.append(" | ".join(_fmt(v) for v in row))
    return "\n".join(lines)


def _fmt(value) -> str:
    if isinstance(value, float):
        # integer-valued floats read better as ints; otherwise shortest repr
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(round(value, 10))
    return str(value)


def local_fallback_answer(result: ExecResult, *, lang: str) -> str:
    """Deterministic zero-LLM answer used when the polishing call fails --
    the query already ran, so its data must still reach the user."""
    head = (f"查询成功执行，返回 {result.row_count} 行结果。"
            f"（自动摘要暂不可用，以下为原始结果）"
            if lang == "zh" else
            f"The query executed and returned {result.row_count} row(s). "
            f"(Summary unavailable; raw result below)")
    shown = min(len(result.rows), MAX_DISPLAY_ROWS)
    note = ""
    if shown < len(result.rows):
        note = (f"\n（仅展示前 {shown} 行）" if lang == "zh"
                else f"\n(showing first {shown} rows)")
    return f"{head}{note}\n{_render_table(result)}"


class AnswerSummarizer:
    def __init__(self, client: ClaudeClient, config: AgentConfig):
        self.client = client
        self.config = config

    # ------------------------------------------------------------------ #
    def summarize(self, *, question: str, exec_result: ExecResult,
                  sql: str) -> str:
        lang = detect_language(question)
        if exec_result.empty:
            return (f"查询成功执行，但没有匹配的行（0 行结果）。"
                    f"可能过滤条件过严，或数据中确实不存在匹配记录。"
                    if lang == "zh" else
                    "The query executed successfully but returned no rows "
                    "(empty result). Filters may be too strict, or no data matches.")

        display = _render_table(exec_result)
        truncation_note = ""
        if exec_result.truncated:
            truncation_note = (
                f"（注意：结果在 {self.config.max_rows} 行处被截断，以下仅展示前 "
                f"{min(len(exec_result.rows), MAX_DISPLAY_ROWS)} 行）"
                if lang == "zh" else
                f"(Note: result was truncated at {self.config.max_rows} rows; "
                f"showing first {min(len(exec_result.rows), MAX_DISPLAY_ROWS)})"
            )

        system = (
            "You turn SQL query results into concise factual answers. Rules: "
            "cite ONLY numbers that appear in the provided result; do not compute "
            "new statistics beyond trivial reading; state the answer first, then "
            "optionally one supporting detail; keep it under 6 sentences. "
            "Answer in the same language as the question."
        )
        user = (
            f"【Question】\n{question}\n\n"
            f"【SQL】\n{sql}\n\n"
            f"【Result】({exec_result.row_count} rows)\n{display}\n{truncation_note}"
        )
        return self.client.generate_text(
            model=self.config.fast_model,
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=self.config.max_summary_tokens,
        )
