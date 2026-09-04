"""The Text2SQL pipeline orchestrator -- a deterministic state machine.

Control flow lives entirely in this module (research/04 verdict): LLM calls
are single-stage generations; the self-correction loop is a bounded retry
whose feedback carries the verbatim error text. No agent framework involved.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import AgentConfig
from .executor import ExecResult, ExecutionFailure, ReadOnlyExecutor
from .generator import GeneratedSQL, SQLGenerator
from .learnings import LearningStore
from .linking import SchemaLinker
from .llm import LLMError, QuotaExhaustedError, make_client
from .retriever import FewShotRetriever
from .schema import DatabaseCatalog, SchemaIntrospector, render_m_schema
from .summarizer import (AnswerSummarizer, detect_language,
                         local_fallback_answer)
from .validator import ValidationError, validate_sql


@dataclass
class AttemptRecord:
    index: int
    sql: str | None
    outcome: str   # success | empty_result | validation_failed | execution_failed | timeout
    detail: str = ""


@dataclass
class PipelineResult:
    status: str                     # success | failed
    question: str
    answer: str
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    attempts: list[AttemptRecord] = field(default_factory=list)
    total_attempts: int = 0
    elapsed_s: float = 0.0
    assumptions: list[str] = field(default_factory=list)
    confidence: str | None = None
    usage_snapshot: dict = field(default_factory=dict)


def _read_if_exists(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


class Text2SQLPipeline:
    """Wires context assembly -> generate -> validate -> execute -> summarize."""

    def __init__(self, config: AgentConfig, client=None,
                 introspector=None, linker=None, retriever=None,
                 generator=None, executor=None, summarizer=None,
                 learnings=None):
        self.config = config
        self.client = client                      # lazy-built when None
        self.introspector = introspector or SchemaIntrospector(
            config.db_path, config.catalog_path)
        self.linker = linker or SchemaLinker(config.full_schema_column_budget)
        self._retriever = retriever               # rebuilt per-run by default
        self.generator = generator
        self.executor = executor or ReadOnlyExecutor(
            config.db_path, max_rows=config.max_rows,
            timeout_s=config.query_timeout_s)
        self.summarizer = summarizer
        self.learnings = (learnings or LearningStore(config.learnings_path)
                          if config.enable_learning else None)
        self._catalog: DatabaseCatalog | None = None

    # ------------------------------------------------------------ components
    def _ensure_client(self):
        if self.client is None:
            self.client = make_client(self.config)
        return self.client

    def catalog(self) -> DatabaseCatalog:
        if self._catalog is None:
            self._catalog = self.introspector.introspect()
        return self._catalog

    def build_retriever(self) -> FewShotRetriever:
        if self._retriever is not None:
            return self._retriever
        paths = [self.config.few_shot_path]
        if (self.config.enable_learning
                and self.config.learnings_path.is_file()):
            paths.append(self.config.learnings_path)
        return FewShotRetriever(paths)

    def _generator(self) -> SQLGenerator:
        if self.generator is None:
            self.generator = SQLGenerator(self._ensure_client(), self.config)
        return self.generator

    def _summarizer(self):
        if self.summarizer is None:
            self.summarizer = AnswerSummarizer(self._ensure_client(), self.config)
        return self.summarizer

    def _usage_snapshot(self) -> dict:
        usage = getattr(self.client, "usage", None)
        return usage.snapshot() if usage is not None and hasattr(usage, "snapshot") else {}

    # ------------------------------------------------------------------ run
    def run(self, question: str, *, execute: bool = True) -> PipelineResult:
        cfg = self.config
        start = time.monotonic()

        catalog = self.catalog()
        linked = sorted(self.linker.select_tables(question, catalog))
        schema_text = render_m_schema(catalog, tables=linked)
        examples = self.build_retriever().retrieve(question, k=cfg.few_shot_k)
        glossary = _read_if_exists(cfg.glossary_path)
        language_hint = detect_language(question)

        attempts: list[AttemptRecord] = []
        last_sql: str | None = None
        feedback_category: str | None = None
        feedback_detail = ""

        result = PipelineResult(status="failed", question=question, answer="")
        final_gen: GeneratedSQL | None = None
        final_exec: ExecResult | None = None

        for attempt_no in range(1, cfg.max_total_attempts + 1):
            try:
                if attempt_no == 1:
                    gen = self._generator().generate(
                        question=question, schema_text=schema_text,
                        examples=examples, glossary=glossary,
                        language_hint=language_hint)
                else:
                    gen = self._generator().generate_repair(
                        question=question, schema_text=schema_text,
                        examples=examples, glossary=glossary,
                        language_hint=language_hint, previous_sql=last_sql or "",
                        error_category=feedback_category or "execution_error",
                        error_detail=feedback_detail)
            except QuotaExhaustedError:
                raise
            except LLMError as exc:
                # gateway down / bad JSON / refusal: burn an attempt and
                # feed back instead of crashing the whole question
                attempts.append(AttemptRecord(attempt_no, None, "llm_error",
                                              str(exc)[:300]))
                feedback_category = "response_error"
                feedback_detail = (f"Previous response was unusable "
                                   f"({type(exc).__name__}): {exc}")
                continue
            last_sql = gen.sql

            # ---- static validation --------------------------------------
            try:
                parsed = validate_sql(gen.sql, catalog, always_limit=cfg.always_limit,
                                      max_rows=cfg.max_rows)
            except ValidationError as exc:
                attempts.append(AttemptRecord(attempt_no, gen.sql,
                                              "validation_failed", str(exc)))
                feedback_category, feedback_detail = "validation_error", str(exc)
                continue

            if not execute:
                # --no-execute debug mode: validated SQL only, no side effects
                attempts.append(AttemptRecord(attempt_no, parsed.sql,
                                              "success", "execution skipped"))
                answer = (f"SQL 已生成并通过静态校验（未执行）：\n{parsed.sql}"
                          if language_hint == "zh" else
                          f"SQL generated and statically validated "
                          f"(not executed):\n{parsed.sql}")
                return PipelineResult(
                    status="success", question=question, answer=answer,
                    sql=parsed.sql, attempts=attempts,
                    total_attempts=attempt_no,
                    elapsed_s=round(time.monotonic() - start, 3),
                    assumptions=list(gen.assumptions),
                    confidence=gen.confidence,
                    usage_snapshot=self._usage_snapshot(),
                )

            # ---- sandboxed execution -------------------------------------
            try:
                exec_result = self.executor.execute(parsed.sql)
            except ExecutionFailure as exc:
                outcome = ("timeout" if exc.category == "timeout"
                           else "execution_failed")
                attempts.append(AttemptRecord(attempt_no, parsed.sql, outcome, str(exc)))
                feedback_category = ("timeout" if exc.category == "timeout"
                                     else "execution_error")
                feedback_detail = str(exc)
                continue

            # ---- success policy -------------------------------------------
            repair_worthy_empty = (
                exec_result.empty and cfg.repair_on_empty_result
                and gen.confidence != "high"
                and attempt_no < cfg.max_total_attempts
            )
            if repair_worthy_empty:
                attempts.append(AttemptRecord(attempt_no, parsed.sql,
                                              "empty_result",
                                              "0 rows returned"))
                feedback_category, feedback_detail = (
                    "empty_result",
                    f"The query returned 0 rows (row count checked). "
                    f"Confidence reported: {gen.confidence}.")
                continue

            outcome = "empty_result" if exec_result.empty else "success"
            attempts.append(AttemptRecord(attempt_no, parsed.sql, outcome))
            final_gen, final_exec = gen, exec_result

            if self.learnings is not None:
                self.learnings.record_success(question, parsed.sql)
            try:
                answer = self._summarizer().summarize(
                    question=question, exec_result=exec_result, sql=parsed.sql)
            except QuotaExhaustedError:
                raise
            except LLMError:
                # the SQL already ran; a flaky polishing call must never
                # turn a successful execution into a crashed question
                answer = local_fallback_answer(exec_result,
                                               lang=language_hint)
            return PipelineResult(
                status="success", question=question, answer=answer,
                sql=parsed.sql, columns=exec_result.columns,
                rows=exec_result.rows, truncated=exec_result.truncated,
                attempts=attempts, total_attempts=attempt_no,
                elapsed_s=round(time.monotonic() - start, 3),
                assumptions=list(final_gen.assumptions),
                confidence=final_gen.confidence,
                usage_snapshot=self._usage_snapshot(),
            )

        # ---- exhausted ----------------------------------------------------
        if self.learnings is not None:
            self.learnings.record_failure(
                question, last_sql, feedback_category or "unknown")
        trace = "; ".join(f"#{a.index} {a.outcome}" for a in attempts)
        result.status = "failed"
        result.answer = (
            f"未能生成可执行的查询（共尝试 {len(attempts)} 次：{trace}）。"
            f"最后一次错误：{feedback_detail[:300]}"
            if detect_language(question) == "zh" else
            f"Failed to produce an executable query after {len(attempts)} "
            f"attempts ({trace}). Last error: {feedback_detail[:300]}"
        )
        result.sql = last_sql
        result.attempts = attempts
        result.total_attempts = len(attempts)
        result.elapsed_s = round(time.monotonic() - start, 3)
        result.usage_snapshot = self._usage_snapshot()
        return result
