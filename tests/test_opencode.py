"""OpenCode Zen (OpenAI-compatible) backend: parity with ClaudeClient's
duck-typed surface so pipeline/generator/summarizer need zero changes."""

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import (LLMError, LLMRefusalError, LLMTruncatedError,
                                OpenCodeClient, QuotaExhaustedError,
                                RATE_LIMIT_DELAYS, make_client)
from text2sql_agent.tool_protocol import ToolCall

SCHEMA = {"type": "object", "properties": {"query": {"type": "string"}}}


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.kwargs_log = []

    def create(self, **kwargs):
        self.kwargs_log.append(kwargs)
        return self.responses.pop(0)


class FakeMsg:
    def __init__(self, content, refusal=None, tool_calls=None, **extra):
        self.content = content
        self.refusal = refusal
        self.tool_calls = tool_calls
        self.role = "assistant"
        for key, value in extra.items():
            setattr(self, key, value)

    def model_dump(self, *, exclude_none=False):
        result = vars(self).copy()
        if exclude_none:
            result = {key: value for key, value in result.items() if value is not None}
        calls = result.get("tool_calls")
        if calls is not None:
            result["tool_calls"] = [call.model_dump(exclude_none=exclude_none) for call in calls]
        return result


class FakeFunction:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments

    def model_dump(self, *, exclude_none=False):
        return {"name": self.name, "arguments": self.arguments}


class FakeToolCall:
    def __init__(self, id_, name, arguments):
        self.id = id_
        self.type = "function"
        self.function = FakeFunction(name, arguments)

    def model_dump(self, *, exclude_none=False):
        return {"id": self.id, "type": self.type, "function": self.function.model_dump()}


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
        raw = type("C", (), {
            "chat": type("Chat", (), {"completions": completions})()})()
        raw.options_kwargs = None
        def with_options(**kwargs):
            raw.options_kwargs = kwargs
            return raw
        raw.with_options = with_options
        client._client = raw
        async def tool_transport(kwargs):
            return completions.create(**kwargs)
        client._tool_transport = tool_transport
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


def test_unpriced_free_model_cost_is_unknown(zen):
    zen.generate_json(model="whatever-free", system="s", messages=[])
    assert zen.usage.cost_usd is None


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


def test_generate_tools_uses_openai_functions_and_preserves_replay_message(mkzen):
    msg = FakeMsg(
        None,
        tool_calls=[
            FakeToolCall("call-1", "search_context", '{"query":"albums"}'),
            FakeToolCall("call-2", "submit_sql", "{bad"),
        ],
        reasoning_content="opaque replay token",
    )
    zen = mkzen(_resp())
    zen._client.chat.completions.responses = [
        type("R", (), {"choices": [FakeChoice(msg)], "usage": FakeUsage(20, 8)})()
    ]

    response = zen.generate_tools(
        model="zen-agent",
        system="agent",
        messages=[
            {"role": "assistant", "content": None, "tool_calls": [{"id": "old", "type": "function", "function": {"name": "list_tables", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old", "name": "list_tables", "content": '[]'},
        ],
        tools=[{"name": "search_context", "description": "Search", "parameters": SCHEMA}],
        max_tokens=333,
        timeout_s=11,
    )

    assert response.calls == [
        ToolCall(id="call-1", name="search_context", arguments={"query": "albums"}),
        ToolCall(id="call-2", name="submit_sql", arguments="{bad"),
    ]
    assert response.message["reasoning_content"] == "opaque replay token"
    sent = zen._client.chat.completions.kwargs_log[-1]
    assert sent["messages"][1]["role"] == "assistant"
    assert sent["messages"][2] == {"role": "tool", "tool_call_id": "old", "name": "list_tables", "content": "[]"}
    assert sent["tools"] == [{"type": "function", "function": {"name": "search_context", "description": "Search", "parameters": SCHEMA}}]
    assert sent["max_tokens"] == 333
    assert sent["timeout"] == 11
    assert zen.usage.input_tokens == 20
    assert zen.usage.output_tokens == 8


def test_generate_tools_returns_no_calls_for_plain_assistant_message(mkzen):
    zen = mkzen(_resp(content="No tool needed"))

    response = zen.generate_tools(model="m", system="s", messages=[], tools=[])

    assert response.calls == []
    assert response.message["content"] == "No tool needed"


def test_generate_tools_normalizes_unsupported_model_error(mkzen):
    zen = mkzen()

    class Unsupported:
        def create(self, **kwargs):
            raise RuntimeError("tools are not supported by this model")

    zen._client = type("C", (), {"chat": type("Chat", (), {"completions": Unsupported()})()})()
    async def unsupported_transport(kwargs):
        return Unsupported().create(**kwargs)
    zen._tool_transport = unsupported_transport
    with pytest.raises(LLMError, match="does not support native tool calling"):
        zen.generate_tools(model="m", system="s", messages=[], tools=[])


def test_generate_tools_maps_rate_limit_to_quota_without_retry(mkzen):
    zen = mkzen()

    class Limited:
        calls = 0

        def create(self, **kwargs):
            self.calls += 1
            raise RuntimeError("Error code: 429 - rate limit exceeded")

    limited = Limited()
    zen._client = type("C", (), {"chat": type("Chat", (), {"completions": limited})()})()
    async def limited_transport(kwargs):
        return limited.create(**kwargs)
    zen._tool_transport = limited_transport
    with pytest.raises(QuotaExhaustedError, match="quota exhausted"):
        zen.generate_tools(model="m", system="s", messages=[], tools=[])
    assert limited.calls == 1


def test_generate_tools_records_usage_before_rejecting_null_message(mkzen):
    response = type("R", (), {
        "choices": [FakeChoice(None)],
        "usage": FakeUsage(17, 4),
    })()
    zen = mkzen(response)

    with pytest.raises(LLMError, match="no assistant message"):
        zen.generate_tools(model="m", system="s", messages=[], tools=[])

    assert zen.usage.calls == 1
    assert zen.usage.input_tokens == 17
    assert zen.usage.output_tokens == 4
