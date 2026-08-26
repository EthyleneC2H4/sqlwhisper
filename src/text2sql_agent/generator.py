"""SQL generation stage: calibrated prompt -> Claude structured output.

Prompt design follows research/03 & /05: M-Schema context, retrieved few-shot
examples, glossary evidence, C3 calibration hints, and a strict JSON contract
(confidence as enum -- structured outputs cannot constrain numeric ranges).
"""

from __future__ import annotations

import json

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydValidationError
from typing_extensions import Literal

from .config import AgentConfig
from .llm import LLMBadJSONError
from .retriever import Example

GEN_JSON_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sql", "confidence", "assumptions", "tables_used"],
    "properties": {
        "sql": {"type": "string",
                "description": "A single SQLite SELECT statement, no trailing semicolon"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "tables_used": {"type": "array", "items": {"type": "string"}},
    },
}


class GeneratedSQL(BaseModel):
    sql: str
    confidence: Literal["high", "medium", "low"]
    assumptions: list[str] = Field(default_factory=list)
    tables_used: list[str] = Field(default_factory=list)


SYSTEM_PROMPT = """You are an expert Text2SQL engine. You write a single SQLite SELECT statement that answers the user's question against the provided schema.

Hard rules:
1. Dialect is SQLite. Output exactly ONE SELECT statement (CTEs are allowed). Never emit INSERT/UPDATE/DELETE/DDL/PRAGMA/ATTACH or multiple statements.
2. Use ONLY tables and columns that appear in the provided 【Schema】 block. Never invent identifiers. If nothing fits, output your best interpretation with confidence "low" and explain in assumptions.
3. Prefer explicit JOIN ... ON over comma joins; qualify columns when names collide.
4. Calibration hints:
   - Do not default to LEFT JOIN where an INNER JOIN is correct.
   - Do not add gratuitous aggregates (e.g. COUNT(*)) just to support ordering.
   - Only add LIMIT when the question asks for top-N / limited rows.
5. The 【Evidence】 block maps business terms to authoritative filters/formulas -- treat it as ground truth.
6. Dates are stored as ISO text 'YYYY-MM-DD'; use strftime()/date() for date math.
7. Respond ONLY with JSON matching the requested schema. "sql" must be executable as-is."""

REPAIR_HINTS = {
    "validation_error": (
        "The SQL was REJECTED by static validation. Fix identifier names "
        "(they must match the schema exactly) and statement constraints."
    ),
    "execution_error": (
        "The SQL failed to execute against the database. Analyze the error "
        "message and fix the query."
    ),
    "timeout": (
        "The query exceeded the time budget. Reduce scanned data: filter earlier, "
        "avoid expensive joins, aggregate incrementally."
    ),
    "empty_result": (
        "The query executed but returned zero rows. Re-examine whether WHERE "
        "filters are too strict or JOIN keys are wrong; consider whether the "
        "business terms need different mapping."
    ),
    "response_error": (
        "Your previous response was unusable (invalid JSON, wrong shape, "
        "truncated, or a refusal). Output complete, valid JSON matching the "
        "requested schema, with all required fields."
    ),
}


def _render_examples(examples: list[Example]) -> str:
    if not examples:
        return ""
    blocks = ["【Few-shot Examples】"]
    for i, ex in enumerate(examples, 1):
        blocks.append(f"-- Example {i}\nQuestion: {ex.question}\nSQL:\n{ex.sql}")
    return "\n\n".join(blocks) + "\n"


def _user_message(schema_text: str, examples: list[Example], glossary: str,
                  question: str, language_hint: str) -> str:
    parts = [f"【Schema】\n{schema_text}"]
    ex_block = _render_examples(list(examples))
    if ex_block:
        parts.append(ex_block)
    if glossary.strip():
        parts.append(f"【Evidence】\n{glossary.strip()}")
    lang_note = ("The question is written in Chinese." if language_hint == "zh"
                 else "The question is written in English.")
    parts.append(f"【Question】\n{question}\n({lang_note})")
    return "\n\n".join(parts)



def _coerce_list(value):
    """Small models emit a bare string where a list is required."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    return value


def _validate_raw(raw: dict) -> GeneratedSQL:
    """Coerce known shape slips, then validate; violations surface as
    LLMBadJSONError so the pipeline repair loop handles them like any
    other unusable response."""
    if not isinstance(raw, dict):
        # valid JSON, wrong type ([...] or "..." or null) -- repairable,
        # whereas letting it reach GeneratedSQL(**raw) leaks a TypeError
        raise LLMBadJSONError(
            f"response is {type(raw).__name__}, expected object: {str(raw)[:120]!r}")
    # zen's "strict" json_schema is best-effort: some responses carry
    # only {"sql": ...}. Fill honest defaults instead of burning an
    # attempt -- an unreported confidence IS low confidence.
    raw.setdefault("assumptions", [])
    raw.setdefault("tables_used", [])
    if not raw.get("confidence"):
        raw["confidence"] = "low"
    for key in ("assumptions", "tables_used"):
        raw[key] = _coerce_list(raw[key])
    try:
        return GeneratedSQL(**raw)
    except PydValidationError as exc:
        raise LLMBadJSONError(f"schema violation: {exc}") from exc


class SQLGenerator:
    def __init__(self, client, config: AgentConfig):
        self.client = client
        self.config = config

    def _messages(self, schema_text: str, examples: list[Example], glossary: str,
                  question: str, language_hint: str) -> list[dict]:
        return [{"role": "user",
                 "content": _user_message(schema_text, examples, glossary,
                                          question, language_hint)}]

    # ------------------------------------------------------------------ #
    def generate(self, *, question: str, schema_text: str,
                 examples: list[Example], glossary: str,
                 language_hint: str) -> GeneratedSQL:
        messages = self._messages(schema_text, examples, glossary,
                                  question, language_hint)
        raw = self._call(messages)
        return _validate_raw(raw)

    def generate_repair(self, *, question: str, schema_text: str,
                        examples: list[Example], glossary: str,
                        language_hint: str, previous_sql: str,
                        error_category: str, error_detail: str) -> GeneratedSQL:
        messages = self._messages(schema_text, examples, glossary,
                                  question, language_hint)
        if previous_sql.strip():
            # only present history; an llm_error on attempt 1 has none, and
            # fabricating an empty assistant turn would lie about provenance
            messages.append({
                "role": "assistant",
                "content": json.dumps({"sql": previous_sql}, ensure_ascii=False),
            })
        hint = REPAIR_HINTS.get(error_category, REPAIR_HINTS["execution_error"])
        feedback = (
            (f"【上次生成的 SQL】\n{previous_sql}\n\n" if previous_sql.strip() else "")
            + f"【校验/执行结果】\n类别: {error_category}\n"
            f"信息（原文）:\n{error_detail}\n\n"
            f"【要求】{hint} 分析原因后输出修正后的 SQL。"
        )
        messages.append({"role": "user", "content": feedback})
        raw = self._call(messages)
        return _validate_raw(raw)

    def _call(self, messages: list[dict]) -> dict:
        cfg = self.config
        return self.client.generate_json(
            model=cfg.main_model,
            system=SYSTEM_PROMPT,
            messages=messages,
            json_schema=GEN_JSON_SCHEMA,
            max_tokens=cfg.max_gen_tokens,
            thinking=cfg.enable_thinking,
        )
