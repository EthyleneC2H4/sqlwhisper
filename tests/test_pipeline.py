"""Pipeline orchestrator tests: deterministic state machine driven by a
scripted LLM over REAL linking/validation/execution components."""

import json
from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import QuotaExhaustedError, UsageLedger
from text2sql_agent.pipeline import Text2SQLPipeline


class ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.usage = UsageLedger()

    def generate_json(self, *, model, system, messages, json_schema=None,
                      max_tokens=4096, thinking=True, effort=None,
                      cache_system=True):
        self.calls.append({"messages": messages})
        self.usage.record(model=model, input_tokens=100, output_tokens=50)
        return self.responses.pop(0)


class StubSummarizer:
    def summarize(self, *, question, exec_result, sql):
        return f"ANSWER({exec_result.row_count} rows)"


class TrackingLearnings:
    def __init__(self):
        self.successes = []
        self.failures = []

    def record_success(self, question, sql):
        self.successes.append((question, sql))

    def record_failure(self, question, sql, error_category):
        self.failures.append((question, sql, error_category))


@pytest.fixture()
def env(tmp_path):
    db = tmp_path / "ecommerce.db"
    build_db(db)
    root = Path(__file__).resolve().parents[1]
    cfg = AgentConfig(
        db_path=db,
        catalog_path=root / "data" / "catalog.json",
        glossary_path=root / "data" / "glossary.md",
        few_shot_path=root / "data" / "few_shot.jsonl",
        learnings_path=tmp_path / "learnings.jsonl",
    )
    return cfg, tmp_path


def _pipeline(env, responses):
    cfg, _tmp = env
    llm = ScriptedLLM(responses)
    pipe = Text2SQLPipeline(cfg, client=llm, summarizer=StubSummarizer())
    return pipe, llm


_GOOD = {"sql": "SELECT COUNT(*) FROM customers",
         "confidence": "high", "assumptions": [], "tables_used": ["customers"]}
_BAD_TABLE = {"sql": "SELECT * FROM users", "confidence": "high",
              "assumptions": [], "tables_used": []}


def test_repairs_after_validation_failure(env):
    pipe, llm = _pipeline(env, [_BAD_TABLE, _GOOD])
    result = pipe.run("有多少位客户？")

    assert result.status == "success"
    assert result.total_attempts == 2
    assert result.attempts[0].outcome == "validation_failed"
    # sql reflects what ACTUALLY executed, incl. injected row cap
    assert "COUNT(*) FROM customers" in result.sql
    assert result.sql.endswith("LIMIT 200")
    assert result.answer == "ANSWER(1 rows)"

    # repair turn carried the verbatim validation error
    msgs = llm.calls[1]["messages"]
    assert len(msgs) == 3
    assert "unknown table 'users'" in msgs[-1]["content"]

    # success learned
    lines = [json.loads(l) for l in env[1].joinpath("learnings.jsonl").read_text().splitlines()]
    assert any(r["ok"] is True for r in lines)

    # usage aggregated across both calls
    assert result.usage_snapshot["calls"] == 2


def test_single_attempt_success(env):
    pipe, llm = _pipeline(env, [_GOOD])
    result = pipe.run("How many customers are there?")
    assert result.status == "success"
    assert result.total_attempts == 1
    assert result.confidence == "high"
    assert result.raw_sql == _GOOD['sql']
    assert result.limit_applied and result.mode == 'workflow'
    assert result.run_id and result.stop_reason == 'finished' and result.trace


def test_optional_model_summary_is_included_in_trace_usage(env):
    class WithSummary(ScriptedLLM):
        def generate_text(self, *, model, **kwargs):
            self.usage.record(model=model, input_tokens=25, output_tokens=8)
            return 'There are 200 customers.'

    cfg, _ = env
    cfg.summary_mode = 'llm'
    result = Text2SQLPipeline(cfg, client=WithSummary([_GOOD])).run('Count customers')
    events = [event for event in result.trace if event['event'] == 'model']
    assert len(events) == result.usage_snapshot['calls'] == 2
    assert events[-1]['stage'] == 'summary'
    assert events[-1]['usage']['total_tokens'] == 33
    assert sum(event['usage']['total_tokens'] for event in events) == result.usage_snapshot['total_tokens']


def test_exhausted_attempts_fails_and_records(env):
    pipe, _llm = _pipeline(env, [
        {"sql": "SELECT * FROM a1", "confidence": "low", "assumptions": [], "tables_used": []},
        {"sql": "SELECT * FROM b2", "confidence": "low", "assumptions": [], "tables_used": []},
        {"sql": "SELECT * FROM c3", "confidence": "low", "assumptions": [], "tables_used": []},
    ])
    result = pipe.run("统计问题")
    assert result.status == "failed"
    assert result.total_attempts == AgentConfig().max_total_attempts
    assert all(a.outcome == "validation_failed" for a in result.attempts)
    assert result.answer  # human-readable failure explanation present

    lines = [json.loads(l) for l in env[1].joinpath("learnings.jsonl").read_text().splitlines()]
    assert any(r["ok"] is False for r in lines)


def test_empty_result_high_confidence_accepted(env):
    empty_sql = {"sql": "SELECT name FROM customers WHERE segment='nope'",
                 "confidence": "high", "assumptions": [], "tables_used": ["customers"]}
    pipe, llm = _pipeline(env, [empty_sql])
    result = pipe.run("有哪些 segment 为 nope 的客户？")
    assert result.status == "success"
    assert result.total_attempts == 1          # high confidence -> trust empty
    assert len(llm.calls) == 1                 # no repair round-trip


def test_empty_result_low_confidence_triggers_repair(env):
    low_empty = {"sql": "SELECT name FROM customers WHERE city='亚特兰蒂斯'",
                 "confidence": "medium", "assumptions": [], "tables_used": ["customers"]}
    pipe, llm = _pipeline(env, [low_empty, _GOOD])
    result = pipe.run("亚特兰蒂斯的客户有哪些？")
    assert result.total_attempts == 2
    msgs = llm.calls[1]["messages"]
    assert "empty_result" in msgs[-1]["content"]


def test_execution_error_repair_path(env):
    """Valid SQL that fails at execution time (ambiguous column reference)."""
    ambiguous = {"sql": "SELECT order_id FROM orders JOIN customers ON customer_id = customer_id",
                 "confidence": "high", "assumptions": [], "tables_used": ["orders", "customers"]}
    pipe, llm = _pipeline(env, [ambiguous, _GOOD])
    result = pipe.run("订单和客户联起来查")
    assert result.status == "success"
    assert result.attempts[0].outcome == "execution_failed"
    assert "ambiguous" in llm.calls[1]["messages"][-1]["content"].lower()


def test_no_execute_mode_returns_validated_sql_without_side_effects(env):
    pipe, llm = _pipeline(env, [_GOOD])
    result = pipe.run("有多少位客户？", execute=False)
    assert result.status == "success"
    assert result.sql.endswith("LIMIT 200")     # validated + LIMIT-injected
    assert result.rows == []                    # nothing executed
    lines = env[1].joinpath("learnings.jsonl").exists()
    assert not lines                            # no learning record either
    # summarizer never invoked -> only 1 LLM call
    assert len(llm.calls) == 1


def test_llm_error_becomes_repairable_attempt(env):
    """Gateway/JSON failures must consume an attempt and feed back, not
    crash the pipeline."""
    class FlakyScripted(ScriptedLLM):
        def generate_json(self, **kw):
            if len(self.calls) == 0:
                self.calls.append({"messages": kw["messages"]})
                self.usage.record(model="m", input_tokens=1, output_tokens=1)
                from text2sql_agent.llm import LLMBadJSONError
                raise LLMBadJSONError("model returned invalid JSON")
            return super().generate_json(**kw)

    cfg, _tmp = env
    llm = FlakyScripted([_GOOD])
    pipe = Text2SQLPipeline(cfg, client=llm, summarizer=StubSummarizer())
    result = pipe.run("有多少位客户？")
    assert result.status == "success"
    assert result.total_attempts == 2
    assert result.attempts[0].outcome == "llm_error"


def test_quota_exhaustion_does_not_enter_repair_loop(env):
    class QuotaLimited(ScriptedLLM):
        def generate_json(self, **kw):
            self.calls.append({"messages": kw["messages"]})
            raise QuotaExhaustedError("daily free quota exhausted")

    cfg, _tmp = env
    llm = QuotaLimited([])
    learnings = TrackingLearnings()
    pipe = Text2SQLPipeline(
        cfg, client=llm, summarizer=StubSummarizer(), learnings=learnings)

    with pytest.raises(QuotaExhaustedError, match="daily free quota"):
        pipe.run("有多少位客户？")

    assert len(llm.calls) == 1
    assert learnings.successes == []
    assert learnings.failures == []


class ExplodingSummarizer:
    """The real summarizer can raise LLMError on the flaky free tier."""

    def __init__(self, client=None, config=None):
        pass

    def summarize(self, *, question, exec_result, sql):
        from text2sql_agent.llm import LLMError
        raise LLMError("request failed after 3 attempts: 503")


class QuotaLimitedSummarizer:
    def summarize(self, *, question, exec_result, sql):
        raise QuotaExhaustedError("daily free quota exhausted")


def test_summarizer_llm_error_degrades_to_local_fallback(env):
    """A successful execution must never become a crashed run just because
    the answer-polishing call failed -- fall back to a deterministic render."""
    pipe, _llm = _pipeline(env, [_GOOD])
    pipe.summarizer = ExplodingSummarizer()
    result = pipe.run("有多少位客户？")

    assert result.status == "success"
    assert result.rows and result.rows[0][0] == 200
    assert "200" in result.answer            # fallback cites the actual data


def test_summarizer_quota_exhaustion_propagates(env):
    pipe, _llm = _pipeline(env, [_GOOD])
    pipe.summarizer = QuotaLimitedSummarizer()

    with pytest.raises(QuotaExhaustedError, match="daily free quota"):
        pipe.run("有多少位客户？")


def test_no_execute_english_question_gets_english_answer(env):
    cfg, _tmp = env
    pipe, _llm = _pipeline(env, [_GOOD])
    result = pipe.run("How many customers are there?", execute=False)
    assert result.status == "success"
    assert "validated" in result.answer.lower()


def test_disabled_learning_neither_loads_nor_records_success_or_failure(env):
    cfg, tmp_path = env
    cfg.enable_learning = False
    cfg.learnings_path.write_text(
        json.dumps({"question": "learned only", "sql": "SELECT 99", "ok": True}) + "\n",
        encoding="utf-8",
    )
    learnings = TrackingLearnings()

    successful = Text2SQLPipeline(
        cfg, client=ScriptedLLM([_GOOD]), summarizer=StubSummarizer(), learnings=learnings)
    assert all(example.source != "learned" for example in successful.build_retriever()._examples)
    assert successful.run("How many customers are there?").status == "success"

    failed = Text2SQLPipeline(
        cfg,
        client=ScriptedLLM([_BAD_TABLE, _BAD_TABLE, _BAD_TABLE]),
        summarizer=StubSummarizer(),
        learnings=learnings,
    )
    assert failed.run("How many customers are there?").status == "failed"
    assert learnings.successes == []
    assert learnings.failures == []
