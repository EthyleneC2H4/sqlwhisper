"""OpenCode Zen (OpenAI-compatible) backend: parity with ClaudeClient's
duck-typed surface so pipeline/generator/summarizer need zero changes."""

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import (LLMRefusalError, LLMTruncatedError,
                                OpenCodeClient, QuotaExhaustedError,
                                RATE_LIMIT_DELAYS, make_client)


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.kwargs_log = []

    def create(self, **kwargs):
        self.kwargs_log.append(kwargs)
        return self.responses.pop(0)


class FakeMsg:
    def __init__(self, content, refusal=None):
        self.content = content
        self.refusal = refusal


class FakeChoice:
    def __init__(self, message, finish_reason="stop"):
        self.message = message
        self.finish_reason = finish_reason


class FakeUsage:
    def __init__(self, prompt, completion):
        self.prompt_tokens = prompt
        self.completion_tokens = completion


def _resp(content="{\"sql\": \"SELECT 1\"}", finish="stop",
          prompt=120, completion=40, refusal=None):
    class R:
        pass
    r = R()
    r.choices = [FakeChoice(FakeMsg(content, refusal), finish)]
    r.usage = FakeUsage(prompt, completion)
    return r


@pytest.fixture()
def mkzen():
    def _make(*responses):
        completions = FakeCompletions(list(responses))
        client = OpenCodeClient(client=object())     # bypass real SDK
        client._client = type("C", (), {
            "chat": type("Chat", (), {"completions": completions})()})()
        return client
    return _make


@pytest.fixture()
def zen(mkzen):
    return mkzen(_resp())


def test_generate_json_parses_and_records_usage(zen):
    out = zen.generate_json(model="m-free", system="sys",
                            messages=[{"role": "user", "content": "q"}],
                            json_schema={"type": "object"})
    assert out == {"sql": "SELECT 1"}
    assert zen.usage.input_tokens == 120
    assert zen.usage.output_tokens == 40
    assert zen.usage.calls == 1


def test_free_model_cost_is_zero(zen):
    zen.generate_json(model="whatever-free", system="s", messages=[])
    assert zen.usage.cost_usd == 0.0


def test_fenced_json_stripped(mkzen):
    zen = mkzen(_resp('```json\n{"a": 1}\n```'))
    out = zen.generate_json(model="m", system="s", messages=[])
    assert out == {"a": 1}


def test_truncation_mapped(mkzen):
    zen = mkzen(_resp(finish="length"))
    with pytest.raises(LLMTruncatedError):
        zen.generate_json(model="m", system="s", messages=[])


def test_refusal_mapped(mkzen):
    zen = mkzen(_resp(refusal="no"))
    with pytest.raises(LLMRefusalError):
        zen.generate_json(model="m", system="s", messages=[])


def test_json_schema_sent_as_strict_response_format(zen):
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    zen.generate_json(model="m", system="s", messages=[], json_schema=schema)
    rf = zen._client.chat.completions.kwargs_log[0]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"] == schema


def test_system_becomes_first_message(zen):
    zen.generate_text(model="m", system="SYSTEM PROMPT",
                      messages=[{"role": "user", "content": "hi"}])
    msgs = zen._client.chat.completions.kwargs_log[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "SYSTEM PROMPT"}
    assert msgs[1]["role"] == "user"


# ------------------------------------------------------------- wiring
def test_config_provider_from_env(monkeypatch):
    monkeypatch.setenv("TEXT2SQL_PROVIDER", "opencode")
    monkeypatch.setenv("TEXT2SQL_OPENCODE_BASE_URL", "https://x/v1")
    cfg = AgentConfig.from_env()
    assert cfg.provider == "opencode"
    assert cfg.opencode_base_url == "https://x/v1"


def test_make_client_factory(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("OPENCODE_API_KEY", "zen-key")
    cfg = AgentConfig(provider="opencode", opencode_base_url="https://z/v1")
    c = make_client(cfg)
    assert isinstance(c, OpenCodeClient)

    cfg2 = AgentConfig()
    assert type(make_client(cfg2)).__name__ == "ClaudeClient"


# --------------------------------------------------------------- retry loop
def test_retries_transient_then_succeeds(mkzen, monkeypatch):
    import text2sql_agent.llm as L
    monkeypatch.setattr(L, "_is_retryable", lambda e: True)

    class Flaky:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("503 upstream")
            return _resp()

    zen = mkzen()
    flaky = Flaky()
    zen._client = type("C", (), {"chat": type("Chat", (),
                                    {"completions": flaky})()})()
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = zen.generate_json(model="m", system="s", messages=[])
    assert out == {"sql": "SELECT 1"}
    assert flaky.calls == 3


def test_empty_content_is_retryable(mkzen, monkeypatch):
    import time as _t
    import text2sql_agent.llm as L
    monkeypatch.setattr(L, "_is_retryable", lambda e: False)
    monkeypatch.setattr(_t, "sleep", lambda s: None)
    zen = mkzen(_resp(content=""), _resp())
    out = zen.generate_json(model="m", system="s", messages=[])
    assert out == {"sql": "SELECT 1"}


def test_null_message_treated_as_empty_and_retried(mkzen, monkeypatch):
    import time as _t
    monkeypatch.setattr(_t, "sleep", lambda s: None)
    zen = mkzen()

    class NullMsgResp:                            # 200 but message is None
        choices = [FakeChoice(None, "stop")]
        usage = FakeUsage(10, 0)

    completions = FakeCompletions([NullMsgResp(), _resp()])
    zen._client = type("C", (), {"chat": type("Chat", (),
                                    {"completions": completions})()})()
    out = zen.generate_json(model="m", system="s", messages=[])
    assert out == {"sql": "SELECT 1"}


def test_rate_limit_uses_long_backoff(mkzen, monkeypatch):
    """Free-tier 429 means a per-minute quota; short retries are useless."""
    import text2sql_agent.llm as L

    class RateLimited:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls < 3:
                # generic per-minute 429 (NOT the daily FreeUsageLimitError,
                # which fails fast elsewhere)
                raise Exception("Error code: 429 - rate limit per minute")
            return _resp()

    sleeps = []
    import time as _t
    monkeypatch.setattr(_t, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(L, "_is_retryable", lambda e: "429" in str(e))

    zen = mkzen()
    rl = RateLimited()
    zen._client = type("C", (), {"chat": type("Chat", (),
                                    {"completions": rl})()})()
    out = zen.generate_json(model="m", system="s", messages=[])
    assert out == {"sql": "SELECT 1"}
    assert sleeps == [RATE_LIMIT_DELAYS[0], RATE_LIMIT_DELAYS[1]]


def test_free_usage_limit_fails_fast_without_retries(mkzen, monkeypatch):
    """FreeUsageLimitError = daily quota gone; waiting seconds never helps
    and across a 40-question eval it wastes hours. Raise immediately."""
    import time as _t

    class DailyLimited:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            raise Exception("Error code: 429 - {'error': {'type': "
                            "'FreeUsageLimitError', 'message': 'Rate limit "
                            "exceeded. Please try again later.'}}")

    sleeps = []
    monkeypatch.setattr(_t, "sleep", lambda s: sleeps.append(s))
    zen = mkzen()
    limited = DailyLimited()
    zen._client = type("C", (), {"chat": type("Chat", (),
                                    {"completions": limited})()})()
    with pytest.raises(QuotaExhaustedError, match="daily free quota"):
        zen.generate_json(model="m", system="s", messages=[])
    assert limited.calls == 1
    assert sleeps == []                      # zero backoff waits
