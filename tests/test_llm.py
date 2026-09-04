"""Unit tests for the Anthropic client wrapper (fully offline via fakes)."""

import pytest

from text2sql_agent.llm import (
    LLMBadJSONError,
    LLMRefusalError,
    LLMTruncatedError,
    ClaudeClient,
    UsageLedger,
)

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


@pytest.fixture()
def fake():
    f = FakeRawClient()
    f._install()
    return f


def _client(fake) -> ClaudeClient:
    return ClaudeClient(client=fake)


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


def test_unknown_model_cost_defaults_to_zero():
    led = UsageLedger()
    led.record(model="unknown-model", input_tokens=10, output_tokens=10,
               cache_read_tokens=0, cache_creation_tokens=0)
    assert led.cost_usd == 0.0


def test_configured_fast_model_has_nonzero_cost():
    led = UsageLedger()
    led.record(model="claude-haiku-4.5", input_tokens=10, output_tokens=10)
    assert led.cost_usd == pytest.approx((10 * 1 + 10 * 5) / 1_000_000)
