"""Explicit workflow baseline over the same context and SQL service as agents."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from .config import AgentConfig
from .context import ContextService, resolve_context
from .executor import ExecutionFailure, ReadOnlyExecutor
from .generator import SQLGenerator
from .learnings import LearningStore
from .linking import SchemaLinker
from .llm import LLMError, QuotaExhaustedError, make_client
from .retriever import Example
from .schema import SchemaIntrospector
from .sql_service import SQLService
from .summarizer import (AnswerSummarizer, LocalAnswerSummarizer, detect_language,
                         local_fallback_answer, validated_answer)
from .validator import ValidationError


@dataclass
class AttemptRecord:
    index: int
    sql: str | None
    outcome: str
    detail: str = ''


@dataclass
class PipelineResult:
    status: str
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
    mode: str = 'workflow'
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    raw_sql: str | None = None
    stop_reason: str = ''
    trace: list[dict] = field(default_factory=list)
    limit_applied: bool = False


class Text2SQLPipeline:
    def __init__(self, config: AgentConfig, client=None, introspector=None,
                 linker=None, retriever=None, generator=None, executor=None,
                 summarizer=None, learnings=None):
        self.config = config = resolve_context(config)
        self.client = client
        self.introspector = introspector or SchemaIntrospector(
            config.db_path, config.catalog_path, timeout_s=config.query_timeout_s)
        self.linker = linker or SchemaLinker(config.full_schema_column_budget)
        self._retriever = retriever
        self.generator = generator
        self.executor = executor or ReadOnlyExecutor(
            config.db_path, max_rows=config.max_rows, timeout_s=config.query_timeout_s)
        self.summarizer = summarizer
        self.learnings = ((learnings or (LearningStore(config.learnings_path)
                          if config.learnings_path else None))
                          if config.enable_learning and not config.memory_snapshot else None)
        self._catalog = None

    def _ensure_client(self):
        if self.client is None:
            self.client = make_client(self.config)
        return self.client

    def catalog(self):
        if self._catalog is None:
            self._catalog = self.introspector.introspect()
        if isinstance(self.learnings, LearningStore):
            self.learnings.database_id = self.config.database_id
            self.learnings.schema_fingerprint = self._catalog.schema_fingerprint()
        return self._catalog

    def _context(self):
        return ContextService(self.config, catalog=self.catalog(),
                              linker=self.linker, retriever=self._retriever)

    def build_retriever(self):
        return self._context().build_retriever()

    def _generator(self):
        if self.generator is None:
            self.generator = SQLGenerator(self._ensure_client(), self.config)
        return self.generator

    def _summarizer(self):
        if self.summarizer is None:
            self.summarizer = (AnswerSummarizer(self._ensure_client(), self.config)
                               if self.config.summary_mode == 'llm'
                               else LocalAnswerSummarizer(self.config))
        return self.summarizer

    def _usage_snapshot(self) -> dict:
        usage = getattr(self.client, 'usage', None)
        return usage.snapshot() if usage is not None and hasattr(usage, 'snapshot') else {}

    def run(self, question: str, *, execute: bool = True) -> PipelineResult:
        cfg, start = self.config, time.monotonic()
        self._catalog = None  # refresh metadata and memory scope on each question
        catalog = self.catalog()
        context = self._context().search(question)
        result = PipelineResult(status='failed', question=question, answer='')
        result.trace.append({'event':'context', 'tables':context['tables'],
                             'sources':context['sources'], 'omitted_tables':context['omitted_tables']})
        service = SQLService(cfg, catalog, self.executor)
        generation_context = dict(question=question, schema_text=context['schema'],
                                  examples=[Example(**e) for e in context['examples']],
                                  glossary=context['glossary'], language_hint=detect_language(question))
        if context.get('directory'):
            generation_context['schema_text'] += '\nTable directory: ' + str(context['directory']['tables'])
        feedback_category, feedback_detail = None, ''
        for index in range(1, cfg.max_total_attempts + 1):
            t0 = time.monotonic()
            before = self._usage_snapshot()
            try:
                gen = (self._generator().generate(**generation_context) if index == 1 else
                       self._generator().generate_repair(**generation_context,
                           previous_sql=result.raw_sql or '',
                           error_category=feedback_category or 'execution_error',
                           error_detail=feedback_detail))
            except QuotaExhaustedError:
                raise
            except LLMError as exc:
                result.attempts.append(AttemptRecord(index, None, 'llm_error', str(exc)[:300]))
                feedback_category, feedback_detail = 'response_error', str(exc)
                continue
            finally:
                after = self._usage_snapshot()
                result.trace.append({'event':'model', 'elapsed_ms':int((time.monotonic()-t0)*1000),
                                     'usage':usage_delta(before, after)})
            result.raw_sql = gen.sql
            t0 = time.monotonic()
            try:
                submitted = service.submit(gen.sql, execute=execute)
            except (ValidationError, ExecutionFailure) as exc:
                if isinstance(exc, ValidationError):
                    outcome, feedback_category = 'validation_failed', 'validation_error'
                else:
                    outcome = 'timeout' if exc.category == 'timeout' else 'execution_failed'
                    feedback_category = exc.category
                feedback_detail = str(exc)
                result.attempts.append(AttemptRecord(index, gen.sql, outcome, feedback_detail))
                result.trace.append({'event':'tool','tool':'submit_sql', 'arguments':{'sql':gen.sql},
                                     'outcome':outcome, 'detail':feedback_detail,
                                     'elapsed_ms':int((time.monotonic()-t0)*1000)})
                continue
            result.sql, result.limit_applied = submitted.sql, submitted.limit_applied
            execution = submitted.execution
            result.trace.append({'event':'tool', 'tool':'submit_sql', 'arguments':{'sql':gen.sql},
                                 'tables':submitted.tables, 'outcome':'success',
                                 'elapsed_ms':int((time.monotonic()-t0)*1000)})
            if (execution is not None and execution.empty and cfg.repair_on_empty_result
                    and gen.confidence != 'high' and index < cfg.max_total_attempts):
                result.attempts.append(AttemptRecord(index, submitted.sql, 'empty_result', '0 rows returned'))
                feedback_category, feedback_detail = 'empty_result', 'The query returned 0 rows.'
                continue
            result.attempts.append(AttemptRecord(index, submitted.sql,
                                   'empty_result' if execution and execution.empty else 'success'))
            result.status = 'success'
            result.stop_reason = 'finished' if execute else 'validated_only'
            result.assumptions, result.confidence = list(gen.assumptions), gen.confidence
            if execution is None:
                result.answer = validated_answer(question, submitted.sql)
            else:
                result.columns, result.rows = execution.columns, execution.rows
                result.truncated = execution.truncated
                if self.learnings is not None:
                    self.learnings.record_success(question, gen.sql)
                summary_start, before_summary = time.monotonic(), self._usage_snapshot()
                try:
                    result.answer = self._summarizer().summarize(
                        question=question, exec_result=execution, sql=submitted.sql)
                except QuotaExhaustedError:
                    raise
                except LLMError:
                    result.answer = local_fallback_answer(execution, lang=detect_language(question))
                finally:
                    summary_usage = usage_delta(before_summary, self._usage_snapshot())
                    if summary_usage.get('calls', 0):
                        result.trace.append({'event':'model', 'stage':'summary',
                            'elapsed_ms':int((time.monotonic()-summary_start)*1000),
                            'usage':summary_usage})
            break
        else:
            result.stop_reason = 'attempt_budget'
            result.sql = result.raw_sql
            result.answer = (f'未能生成可执行查询。最后错误：{feedback_detail[:300]}'
                             if detect_language(question) == 'zh' else
                             f'Failed to produce an executable query. Last error: {feedback_detail[:300]}')
            if self.learnings is not None:
                self.learnings.record_failure(question, result.raw_sql, feedback_category or 'unknown')
        result.total_attempts = len(result.attempts)
        result.elapsed_s = round(time.monotonic() - start, 3)
        result.usage_snapshot = self._usage_snapshot()
        return result


def usage_delta(before: dict, after: dict) -> dict:
    return {key: (None if value is None or before.get(key, 0) is None
                  else value - before.get(key, 0))
            for key, value in after.items() if value is None or isinstance(value, (int, float))}
