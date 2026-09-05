"""Unit tests for the Anthropic client wrapper (fully offline via fakes)."""

import pytest
import time
from threading import Event

from text2sql_agent.llm import (
    LLMBadJSONError,
    LLMError,
    LLMRefusalError,
    LLMTruncatedError,
    ClaudeClient,
    UsageLedger,
)
from text2sql_agent.tool_protocol import ToolCall

SCHEMA = {
    "type": "object",
    "properties": {"sql": {"type": "string"}},
    "required": ["sql"],
}


class _FakeUsage(dict):
    """Dict-like usage supporting attribute access like the SDK object."""

    def __getattr__(self, item):
        try:
            return self[item]
        except KeyError as e:  # pragma: no cover
            raise AttributeError(item) from e


class _FakeBlock(dict):
    def __init__(self, type_, text=""):
        super().__init__(type=type_, text=text)

    def __getattr__(self, item):
        try:
            return self[item]
        except KeyError as e:
            raise AttributeError(item) from e


class _FakeMessage(dict):
    def __init__(self, *, text='{"sql": "SELECT 1"}', stop_reason="end_turn", usage=None):
        super().__init__(
            content=[_FakeBlock("text", text)],
            stop_reason=stop_reason,
            usage=usage
            or _FakeUsage(
                input_tokens=100,
                output_tokens=50,
                cache_read_input_tokens=200,
                cache_creation_input_tokens=10,
            ),
        )

    def __getattr__(self, item):
        try:
            return self[item]
        except KeyError as e:
            raise AttributeError(item) from e


class _FakeStream:
    def __init__(self, message):
        self._message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self._message


class FakeRawClient:
    """Records kwargs; returns canned messages for both create and stream."""

    def __init__(self, message=None):
        self.message = message or _FakeMessage()
        self.create_kwargs = None
        self.stream_kwargs = None
        self.options_kwargs = None

    class messages:  # replaced per-instance below
        pass

    def _install(self):
        outer = self

        class Messages:
            def create(self, **kwargs):
                outer.create_kwargs = kwargs
                return outer.message

            def stream(self, **kwargs):
                outer.stream_kwargs = kwargs
                return _FakeStream(outer.message)

        self.messages = Messages()

    def with_options(self, **kwargs):
        self.options_kwargs = kwargs
        return self


@pytest.fixture()
def fake():
    f = FakeRawClient()
    f._install()
    return f


def _client(fake) -> ClaudeClient:
    return ClaudeClient(client=fake)


def _tool_client(fake, transport=None) -> ClaudeClient:
    if transport is None:
        async def transport(kwargs):
            return fake.messages.create(**kwargs)
    return ClaudeClient(client=fake, tool_transport=transport)


def test_generate_json_builds_structured_request(fake):
    out = _client(fake).generate_json(
        model="claude-opus-5",
        system="sys prompt",
        messages=[{"role": "user", "content": "q"}],
        json_schema=SCHEMA,
        max_tokens=4096,
        thinking=True,
    )
    assert out == {"sql": "SELECT 1"}
    sent = fake.stream_kwargs or fake.create_kwargs
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["output_config"]["format"]["schema"] == SCHEMA
    # system cached as block list
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["model"] == "claude-opus-5"


def test_generate_json_create_path_without_thinking(fake):
    _client(fake).generate_json(
        model="claude-haiku-4.5",
        system="s",
        messages=[{"role": "user", "content": "q"}],
        json_schema=SCHEMA,
        max_tokens=1024,
        thinking=False,
    )
    assert fake.stream_kwargs is None       # went through create
    assert fake.create_kwargs["model"] == "claude-haiku-4.5"
    assert "thinking" not in fake.create_kwargs


def test_refusal_and_truncation_raise(fake):
    c = _client(fake)
    fake.message = _FakeMessage(stop_reason="refusal")
    with pytest.raises(LLMRefusalError):
        c.generate_json(model="m", system="s", messages=[{"role": "user", "content": "q"}],
                        json_schema=SCHEMA, max_tokens=1024, thinking=False)
    fake.message = _FakeMessage(stop_reason="max_tokens")
    with pytest.raises(LLMTruncatedError):
        c.generate_json(model="m", system="s", messages=[{"role": "user", "content": "q"}],
                        json_schema=SCHEMA, max_tokens=1024, thinking=False)


def test_fenced_json_tolerated(fake):
    fake.message = _FakeMessage(text='```json\n{"sql": "SELECT 2"}\n```')
    out = _client(fake).generate_json(model="m", system="s",
                                      messages=[{"role": "user", "content": "q"}],
                                      json_schema=SCHEMA, max_tokens=1024, thinking=False)
    assert out == {"sql": "SELECT 2"}


def test_bad_json_raises(fake):
    fake.message = _FakeMessage(text="not json at all {")
    with pytest.raises(LLMBadJSONError):
        _client(fake).generate_json(model="m", system="s",
                                    messages=[{"role": "user", "content": "q"}],
                                    json_schema=SCHEMA, max_tokens=1024, thinking=False)


def test_usage_ledger_accumulates_and_costs(fake):
    c = _client(fake)
    for _ in range(2):
        c.generate_json(model="claude-opus-5", system="s",
                        messages=[{"role": "user", "content": "q"}],
                        json_schema=SCHEMA, max_tokens=1024, thinking=False)
    led = c.usage
    assert led.calls == 2
    assert led.input_tokens == 200
    assert led.output_tokens == 100
    assert led.cache_read_tokens == 400
    # cost: in 100*2 @5/MTok + out 50*2 @25 + cache_read 200*2 @0.1*5
    #       + cache_write 10*2 @1.25*5
    expected = (200 * 5 + 100 * 25 + 400 * 0.5 + 20 * 6.25) / 1_000_000
    assert abs(led.cost_usd - expected) < 1e-12


def test_generate_text_plain(fake):
    fake.message = _FakeMessage(text="答案是 42")
    out = _client(fake).generate_text(model="claude-haiku-4.5", system="s",
                                      messages=[{"role": "user", "content": "q"}],
                                      max_tokens=512)
    assert out == "答案是 42"
    assert "thinking" not in fake.create_kwargs


def test_unknown_model_cost_is_not_reported_as_free():
    led = UsageLedger()
    led.record(model="unknown-model", input_tokens=10, output_tokens=10,
               cache_read_tokens=0, cache_creation_tokens=0)
    assert led.cost_usd is None
    assert led.snapshot()["cost_usd"] is None


def test_configured_fast_model_has_nonzero_cost():
    led = UsageLedger()
    led.record(model="claude-haiku-4.5", input_tokens=10, output_tokens=10)
    assert led.cost_usd == pytest.approx((10 * 1 + 10 * 5) / 1_000_000)


def test_generate_tools_translates_tools_and_replays_anthropic_blocks(fake):
    fake.message = _FakeMessage()
    fake.message["content"] = [
        _FakeBlock("thinking", "private chain"),
        {"type": "tool_use", "id": "tool-1", "name": "get_schema", "input": {"table": "Album"}},
        {"type": "tool_use", "id": "tool-2", "name": "submit_sql", "input": "{broken"},
    ]
    response = _tool_client(fake).generate_tools(
        model="claude-haiku-4.5",
        system="agent",
        messages=[
            {"role": "assistant", "content": [{"type": "tool_use", "id": "old", "name": "list_tables", "input": {}}]},
            {"role": "tool", "tool_call_id": "old", "name": "list_tables", "content": '["Album"]'},
            {"role": "tool", "tool_call_id": "old-2", "name": "get_schema", "content": '{"columns":[]}'},
        ],
        tools=[{"name": "get_schema", "description": "Inspect a table", "parameters": SCHEMA}],
        max_tokens=777,
        timeout_s=9,
    )

    assert response.calls == [
        ToolCall(id="tool-1", name="get_schema", arguments={"table": "Album"}),
        ToolCall(id="tool-2", name="submit_sql", arguments="{broken"),
    ]
    assert response.message["content"][0]["type"] == "thinking"
    sent = fake.create_kwargs
    assert sent["tools"] == [{"name": "get_schema", "description": "Inspect a table", "input_schema": SCHEMA}]
    assert sent["messages"][1] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "old", "content": '["Album"]'},
            {"type": "tool_result", "tool_use_id": "old-2", "content": '{"columns":[]}'},
        ],
    }
    assert sent["timeout"] == 9
    assert sent["max_tokens"] == 777


def test_generate_tools_returns_empty_calls_for_text_only_response(fake):
    fake.message = _FakeMessage(text="I need more context")

    response = _tool_client(fake).generate_tools(
        model="claude-haiku-4.5", system="agent", messages=[], tools=[]
    )

    assert response.calls == []
    assert response.message == {
        "role": "assistant",
        "content": [{"type": "text", "text": "I need more context"}],
    }


def test_generate_tools_normalizes_provider_errors():
    class BrokenMessages:
        def create(self, **kwargs):
            raise RuntimeError("model does not support tools")

    raw = type("Raw", (), {"messages": BrokenMessages()})()
    with pytest.raises(LLMError, match="does not support native tool calling"):
        _tool_client(raw).generate_tools(
            model="old-model", system="agent", messages=[], tools=[]
        )


def test_generate_tools_enforces_wall_deadline_and_cancels_transport():
    entered = Event()
    cancelled = Event()

    async def drip_forever(kwargs):
        import asyncio

        entered.set()
        try:
            while True:
                await asyncio.sleep(0.01)
        finally:
            cancelled.set()

    client = ClaudeClient(client=object(), tool_transport=drip_forever)
    started = time.monotonic()
    with pytest.raises(LLMError, match="deadline exceeded"):
        client.generate_tools(
            model="claude-haiku-4.5", system="agent", messages=[], tools=[],
            timeout_s=0.05,
        )

    assert time.monotonic() - started < 0.3
    assert entered.is_set()
    assert cancelled.is_set()
