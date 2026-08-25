import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.executor import ExecResult
from text2sql_agent.summarizer import AnswerSummarizer, detect_language


class RecordingLLM:
    def __init__(self, reply="共有 3 位 VIP 客户。"):
        self.reply = reply
        self.calls = []

    @property
    def usage(self):
        from text2sql_agent.llm import UsageLedger
        return UsageLedger()

    def generate_text(self, *, model, system, messages, max_tokens=2048,
                      effort=None, cache_system=True):
        self.calls.append({"model": model, "system": system,
                           "messages": messages, "max_tokens": max_tokens})
        return self.reply


def _result(rows, cols=("n",), truncated=False):
    return ExecResult(columns=list(cols), rows=list(rows), truncated=truncated,
                      elapsed_ms=5, row_count=len(rows), empty=len(rows) == 0)


def test_detect_language():
    assert detect_language("有多少位VIP客户？") == "zh"
    assert detect_language("how many customers?") == "en"
    assert detect_language("VIP 客户 how many") in ("zh", "en")
    # pure-ASCII ratio decides: mostly CJK -> zh
    assert detect_language("客户客户客户abc") == "zh"


def test_empty_result_skips_llm_and_localizes():
    llm = RecordingLLM()
    s = AnswerSummarizer(llm, AgentConfig())
    zh = s.summarize(question="有哪些已取消订单？", exec_result=_result([]), sql="SELECT 1")
    assert llm.calls == []
    assert "没有" in zh or "无" in zh or "0" in zh
    en = s.summarize(question="any cancelled orders?", exec_result=_result([]), sql="SELECT 1")
    assert en != zh and llm.calls == []


def test_normal_call_uses_fast_model_without_thinking_path():
    llm = RecordingLLM()
    s = AnswerSummarizer(llm, AgentConfig())
    out = s.summarize(
        question="每个月的销售额是多少？",
        exec_result=_result([(31.0,)], cols=("month_count",)),
        sql="SELECT COUNT(*) FROM orders",
    )
    assert out == "共有 3 位 VIP 客户。"
    call = llm.calls[0]
    assert call["model"] == AgentConfig().fast_model
    user_msg = call["messages"][0]["content"]
    assert "每个月的销售额是多少？" in user_msg
    assert "SELECT COUNT(*) FROM orders" in user_msg
    assert "(31.0)" in user_msg or "31" in user_msg.split("month_count")[-1]


def test_truncation_flag_in_prompt():
    llm = RecordingLLM()
    s = AnswerSummarizer(llm, AgentConfig())
    rows = [(i,) for i in range(30)]
    s.summarize(question="q", exec_result=_result(rows, truncated=True), sql="SELECT 1")
    assert "截断" in llm.calls[0]["messages"][0]["content"] or \
           "truncated" in llm.calls[0]["messages"][0]["content"]


def test_display_rows_capped_at_20():
    llm = RecordingLLM()
    s = AnswerSummarizer(llm, AgentConfig())
    rows = [(i,) for i in range(100)]
    s.summarize(question="q", exec_result=_result(rows), sql="SELECT 1")
    user_msg = llm.calls[0]["messages"][0]["content"]
    assert "| 19 |" in user_msg or "19" in user_msg
    assert "| 99 |" not in user_msg
