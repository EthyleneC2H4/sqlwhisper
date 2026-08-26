import pytest
from pydantic import ValidationError

from text2sql_agent.config import AgentConfig
from text2sql_agent.generator import GEN_JSON_SCHEMA, GeneratedSQL, SQLGenerator
from text2sql_agent.llm import UsageLedger
from text2sql_agent.retriever import Example


class ScriptedLLM:
    """Fake ClaudeClient returning canned JSON dicts, recording calls."""

    def __init__(self, responses=None):
        self.responses = list(responses or [
            {"sql": "SELECT 1", "confidence": "high", "assumptions": [],
             "tables_used": ["t"]}])
        self.calls = []

    @property
    def usage(self):
        return UsageLedger()

    def generate_json(self, *, model, system, messages, json_schema=None,
                      max_tokens=4096, thinking=True, effort=None,
                      cache_system=True):
        self.calls.append({"model": model, "system": system, "messages": messages,
                           "json_schema": json_schema, "max_tokens": max_tokens,
                           "thinking": thinking})
        if not self.responses:
            raise AssertionError("ScriptedLLM exhausted")
        return self.responses.pop(0)


SCHEMA_TEXT = "【DB_ID】ecommerce\n# orders\n[(order_id) INTEGER 主键]"
EXAMPLES = [Example(question="每个月的销售额",
                    sql="SELECT strftime('%Y-%m', order_date) FROM orders")]
GLOSSARY = "VIP客户 -> segment='vip'"


def _gen(llm):
    return SQLGenerator(llm, AgentConfig())


def test_generate_builds_grounded_prompt():
    llm = ScriptedLLM()
    out = _gen(llm).generate(
        question="上个月卖了多少？", schema_text=SCHEMA_TEXT,
        examples=EXAMPLES, glossary=GLOSSARY, language_hint="zh")
    call = llm.calls[0]
    assert call["json_schema"] == GEN_JSON_SCHEMA
    assert call["model"] == AgentConfig().main_model
    user_msg = call["messages"][0]["content"]
    assert "【Schema】" in user_msg and SCHEMA_TEXT in user_msg
    assert "【Evidence】" in user_msg and GLOSSARY in user_msg
    assert "【Question】" in user_msg and "上个月卖了多少？" in user_msg
    assert EXAMPLES[0].sql in user_msg          # few-shot SQL injected
    assert EXAMPLES[0].question in user_msg
    assert "SQLite" in call["system"]           # dialect stated in rules
    assert out.sql == "SELECT 1" and out.confidence == "high"


def test_generate_no_examples_section_when_empty():
    llm = ScriptedLLM()
    _gen(llm).generate(question="q", schema_text=SCHEMA_TEXT,
                       examples=[], glossary="", language_hint="en")
    user_msg = llm.calls[0]["messages"][0]["content"]
    assert "【Few-shot Examples】" not in user_msg


def test_repair_appends_feedback_turn():
    llm = ScriptedLLM(responses=[
        {"sql": "SELECT nope FROM x", "confidence": "high", "assumptions": [],
         "tables_used": []},
        {"sql": "SELECT 1", "confidence": "medium", "assumptions": [], "tables_used": []},
    ])
    gen = _gen(llm)
    gen.generate(question="q", schema_text=SCHEMA_TEXT, examples=[],
                 glossary="", language_hint="zh")
    gen.generate_repair(question="q", schema_text=SCHEMA_TEXT, examples=[],
                        glossary="", language_hint="zh",
                        previous_sql="SELECT nope FROM x",
                        error_category="validation_error",
                        error_detail="unknown table 'x'; allowed: orders, customers")
    msgs = llm.calls[-1]["messages"]
    assert len(msgs) == 3                        # user + assistant + feedback user
    assert msgs[1]["role"] == "assistant"
    feedback = msgs[2]["content"]
    assert msgs[2]["role"] == "user"
    assert "SELECT nope FROM x" in feedback      # previous sql echoed
    assert "validation_error" in feedback        # category named
    assert "unknown table 'x'" in feedback       # verbatim detail preserved


def test_confidence_enum_enforced():
    with pytest.raises(ValidationError):
        GeneratedSQL(sql="SELECT 1", confidence="certain")


def test_generated_defaults():
    g = GeneratedSQL(sql="SELECT 1", confidence="low")
    assert g.assumptions == [] and g.tables_used == []


def test_string_assumptions_coerced_to_list():
    """Small models sometimes return a bare string for list fields."""
    llm = ScriptedLLM([{"sql": "SELECT 1", "confidence": "high",
                        "assumptions": "only one filter applied",
                        "tables_used": ["customers"]}])
    out = _gen(llm).generate(question="q", schema_text="s",
                             examples=[], glossary="", language_hint="zh")
    assert out.assumptions == ["only one filter applied"]


def test_missing_fields_get_honest_defaults():
    """Zen gateway's 'strict' json_schema is best-effort: some responses
    carry only {'sql': ...}. Default rather than burn an attempt."""
    llm = ScriptedLLM([{"sql": "SELECT COUNT(*) FROM customers"}])
    out = _gen(llm).generate(question="q", schema_text="s",
                             examples=[], glossary="", language_hint="zh")
    assert out.confidence == "low"          # unreported -> low, drives repair policy
    assert out.assumptions == [] and out.tables_used == []


def test_non_object_json_raises_repairable_error():
    """A JSON array/string parses fine but isn't a response object; it must
    surface as LLMBadJSONError (repairable) instead of leaking TypeError."""
    from text2sql_agent.llm import LLMBadJSONError

    llm = ScriptedLLM(['["not", "an", "object"]'])
    with pytest.raises(LLMBadJSONError):
        _gen(llm).generate(question="q", schema_text="s",
                           examples=[], glossary="", language_hint="zh")


def test_response_error_is_a_known_repair_category():
    from text2sql_agent.generator import REPAIR_HINTS
    assert "response_error" in REPAIR_HINTS


def test_repair_omits_assistant_turn_when_no_previous_sql():
    """An llm_error on attempt 1 has no previous SQL; fabricating an empty
    assistant turn plus validation hint lies to the model about history."""
    llm = ScriptedLLM([{"sql": "SELECT 1", "confidence": "low",
                        "assumptions": [], "tables_used": []}])
    _gen(llm).generate_repair(
        question="q", schema_text=SCHEMA_TEXT, examples=[], glossary="",
        language_hint="zh", previous_sql="",
        error_category="response_error",
        error_detail="Previous response was unusable (LLMBadJSONError): x")
    msgs = llm.calls[-1]["messages"]
    assert all(m["role"] != "assistant" for m in msgs)
    assert "response_error" in msgs[-1]["content"]
