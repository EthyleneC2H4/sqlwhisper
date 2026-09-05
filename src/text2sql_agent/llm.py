"""LLM backends: Anthropic (default) and OpenCode Zen (OpenAI-compatible).

Both clients expose the same duck-typed surface -- generate_json /
generate_text / usage ledger -- so pipeline, generator, and summarizer are
provider-agnostic. All request shapes for the Anthropic path were verified
against the installed `anthropic` 1.x SDK; the Zen path uses the official
`openai` SDK against an OpenAI-compatible endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import anthropic

from .tool_protocol import ToolCall, ToolResponse

logger = logging.getLogger(__name__)

ToolTransport = Callable[[dict], Awaitable[Any]]

OPENCODE_DEFAULT_BASE_URL = "https://opencode.ai/zen/v1"

# model -> (input $/MTok, output $/MTok); cache reads billed at 0.1x input,
# cache writes (5m TTL) at 1.25x input.
PRICE_TABLE: dict[str, tuple[float, float]] = {
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-sonnet-5": (3.0, 15.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-4.5": (1.0, 5.0),
}
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25


class LLMError(Exception):
    pass


class QuotaExhaustedError(LLMError):
    """The provider's usage pool is exhausted and cannot be retried now."""


class LLMRefusalError(LLMError):
    stop_reason = "refusal"


class LLMTruncatedError(LLMError):
    stop_reason = "max_tokens"


class LLMBadJSONError(LLMError):
    pass


@dataclass
class UsageLedger:
    """Accumulates token usage and cost estimates across calls."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    calls: int = 0
    _cost_usd: float = field(default=0.0, repr=False)
    _has_unknown_price: bool = field(default=False, repr=False)

    def record(self, *, model: str, input_tokens: int = 0, output_tokens: int = 0,
               cache_read_tokens: int = 0, cache_creation_tokens: int = 0) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_read_tokens += cache_read_tokens
        self.cache_creation_tokens += cache_creation_tokens
        self.calls += 1
        prices = PRICE_TABLE.get(model)
        if prices:
            in_rate, out_rate = prices
            self._cost_usd += (
                input_tokens * in_rate
                + output_tokens * out_rate
                + cache_read_tokens * in_rate * CACHE_READ_FACTOR
                + cache_creation_tokens * in_rate * CACHE_WRITE_FACTOR
            ) / 1_000_000
        else:
            self._has_unknown_price = True

    def add_message(self, message, model: str) -> None:
        usage = getattr(message, "usage", None)
        g = lambda name: int(getattr(usage, name, 0) or 0)  # noqa: E731
        self.record(
            model=model,
            input_tokens=g("input_tokens"),
            output_tokens=g("output_tokens"),
            cache_read_tokens=g("cache_read_input_tokens"),
            cache_creation_tokens=g("cache_creation_input_tokens"),
        )

    @property
    def cost_usd(self) -> float | None:
        return None if self._has_unknown_price else self._cost_usd

    def snapshot(self) -> dict:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens
                            + self.cache_read_tokens + self.cache_creation_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "cost_usd": (
                None if self.cost_usd is None else round(self.cost_usd, 6)
            ),
        }


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        first_nl = t.find("\n")
        if first_nl != -1:
            t = t[first_nl + 1:]
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def _plain(value: Any) -> Any:
    """Convert SDK response models to JSON-shaped values without dropping
    opaque replay fields such as Anthropic thinking signatures."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _plain(model_dump(exclude_none=True))
        except TypeError:                     # small test doubles / old SDKs
            return _plain(model_dump())
    return value


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _tool_arguments(value: Any) -> dict | str:
    """Parse object arguments while retaining invalid/non-object payloads."""
    value = _plain(value)
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value
        return parsed if isinstance(parsed, dict) else value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


class _ToolDeadlineExceeded(Exception):
    pass


def _run_tool_transport(transport: ToolTransport, kwargs: dict,
                        timeout_s: float) -> Any:
    """Run an async provider call behind a wall-clock deadline.

    Most callers have no running event loop, including graph worker threads.
    If a synchronous caller happens to be inside one, a joined helper thread
    owns the temporary loop; it is never left running after this function
    returns.
    """
    deadline = time.monotonic() + timeout_s

    async def bounded_request() -> Any:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ToolDeadlineExceeded
        try:
            return await asyncio.wait_for(transport(kwargs), timeout=remaining)
        except asyncio.TimeoutError as exc:
            raise _ToolDeadlineExceeded from exc

    def run() -> Any:
        return asyncio.run(bounded_request())

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run()

    result: list[Any] = []
    errors: list[BaseException] = []

    def thread_target() -> None:
        try:
            result.append(run())
        except BaseException as exc:            # forwarded after join
            errors.append(exc)

    worker = threading.Thread(target=thread_target, name="text2sql-tool-request")
    worker.start()
    worker.join()
    if errors:
        raise errors[0]
    return result[0]


def _anthropic_tool_transport(*, api_key: str | None = None,
                              base_url: str | None = None) -> ToolTransport:
    async def request(kwargs: dict) -> Any:
        async with anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
        ) as client:
            return await client.messages.create(**kwargs)
    return request


def _openai_tool_transport(*, api_key: str, base_url: str) -> ToolTransport:
    async def request(kwargs: dict) -> Any:
        import openai

        async with openai.AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
        ) as client:
            return await client.chat.completions.create(**kwargs)
    return request


def _validate_tool_request(tools: list[dict], timeout_s: float) -> None:
    if timeout_s <= 0:
        raise LLMError("tool request timeout_s must be positive")
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise LLMError("invalid tool definition: name must be a string")
        if not isinstance(tool.get("description"), str):
            raise LLMError(
                f"invalid tool definition {tool['name']!r}: description must be a string"
            )
        if not isinstance(tool.get("parameters"), dict):
            raise LLMError(
                f"invalid tool definition {tool['name']!r}: parameters must be an object"
            )


def _normalize_tool_error(provider: str, model: str, exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    detail = str(exc) or type(exc).__name__
    lowered = detail.lower()
    status = getattr(exc, "status_code", None)
    if _is_daily_quota_exhausted(exc) or _is_rate_limit(exc) or status == 429:
        return QuotaExhaustedError(
            f"{provider} quota exhausted for tool request ({model}): {detail}"
        )
    unsupported = (
        "not support" in lowered
        or "does not support" in lowered
        or "unsupported" in lowered
        or "unknown field" in lowered
        or "unrecognized" in lowered
    ) and ("tool" in lowered or "function" in lowered)
    if unsupported:
        return LLMError(
            f"{provider} model {model!r} does not support native tool calling: {detail}"
        )
    return LLMError(f"{provider} tool request failed for model {model!r}: {detail}")


def _anthropic_messages(messages: list[dict]) -> list[dict]:
    result: list[dict] = []
    previous_role: str | None = None
    for message in messages:
        role = message.get("role")
        if role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                raise LLMError("tool reply is missing tool_call_id")
            tool_result = {
                "type": "tool_result",
                "tool_use_id": call_id,
                "content": message.get("content", ""),
            }
            if previous_role == "tool":
                result[-1]["content"].append(tool_result)
            else:
                result.append({"role": "user", "content": [tool_result]})
        elif role in {"user", "assistant"}:
            result.append({"role": role, "content": _plain(message.get("content", ""))})
        else:
            raise LLMError(f"unsupported message role for tool request: {role!r}")
        previous_role = role
    return result


class ClaudeClient:
    """Thin wrapper over the official SDK with the seams tests need."""

    def __init__(self, client=None, *, tool_transport: ToolTransport | None = None,
                 api_key: str | None = None, base_url: str | None = None):
        # Zero-arg Anthropic() picks up ANTHROPIC_API_KEY from the environment.
        self._client = client if client is not None else anthropic.Anthropic(
            api_key=api_key, base_url=base_url
        )
        self._tool_transport = tool_transport
        if self._tool_transport is None and client is None:
            self._tool_transport = _anthropic_tool_transport(
                api_key=api_key, base_url=base_url
            )
        self.usage = UsageLedger()

    # ------------------------------------------------------------------ #
    def generate_json(self, *, model: str, system: str,
                      messages: list[dict], json_schema: dict | None = None,
                      max_tokens: int = 4096, thinking: bool = True,
                      effort: str | None = None,
                      cache_system: bool = True) -> dict:
        text = self._complete(
            model=model, system=system, messages=messages, max_tokens=max_tokens,
            json_schema=json_schema, thinking=thinking, effort=effort,
            cache_system=cache_system,
        )
        try:
            return json.loads(_strip_fences(text))
        except json.JSONDecodeError as exc:
            raise LLMBadJSONError(f"model returned invalid JSON: {exc}: {text[:200]!r}") from exc

    def generate_text(self, *, model: str, system: str,
                      messages: list[dict], max_tokens: int = 2048,
                      effort: str | None = None,
                      cache_system: bool = True) -> str:
        return self._complete(
            model=model, system=system, messages=messages, max_tokens=max_tokens,
            json_schema=None, thinking=False, effort=effort,
            cache_system=cache_system,
        )

    def generate_tools(self, *, model: str, system: str,
                       messages: list[dict], tools: list[dict],
                       max_tokens: int = 2048,
                       timeout_s: float = 120) -> ToolResponse:
        """Make one bounded Anthropic native-tool decision."""
        _validate_tool_request(tools, timeout_s)
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": _anthropic_messages(messages),
            "tools": [
                {
                    "name": tool["name"],
                    "description": tool["description"],
                    "input_schema": tool["parameters"],
                }
                for tool in tools
            ],
            "timeout": timeout_s,
        }
        if self._tool_transport is None:
            raise LLMError(
                "custom Anthropic clients require an async tool_transport "
                "for cancellable native tool calls"
            )
        try:
            message = _run_tool_transport(self._tool_transport, kwargs, timeout_s)
        except _ToolDeadlineExceeded as exc:
            raise LLMError(
                f"Anthropic tool request deadline exceeded after {timeout_s:g}s"
            ) from exc
        except Exception as exc:                 # noqa: BLE001
            raise _normalize_tool_error("Anthropic", model, exc) from exc

        self.usage.add_message(message, model)
        stop = _field(message, "stop_reason", "end_turn")
        if stop == "refusal":
            raise LLMRefusalError("model refused the tool request")
        if stop == "max_tokens":
            raise LLMTruncatedError("tool response truncated at max_tokens")

        blocks = [_plain(block) for block in (_field(message, "content", []) or [])]
        calls: list[ToolCall] = []
        for block in blocks:
            if _field(block, "type") != "tool_use":
                continue
            call_id = _field(block, "id")
            name = _field(block, "name")
            if not isinstance(call_id, str) or not isinstance(name, str):
                raise LLMError("Anthropic returned a malformed tool call without id/name")
            calls.append(ToolCall(
                id=call_id,
                name=name,
                arguments=_tool_arguments(_field(block, "input")),
            ))
        return ToolResponse(
            calls=calls,
            message={"role": "assistant", "content": blocks},
        )

    # ------------------------------------------------------------------ #
    def _complete(self, *, model: str, system: str, messages: list[dict],
                  max_tokens: int, json_schema: dict | None,
                  thinking: bool, effort: str | None,
                  cache_system: bool) -> str:
        system_param: str | list[dict]
        if cache_system:
            system_param = [{"type": "text", "text": system,
                             "cache_control": {"type": "ephemeral"}}]
        else:
            system_param = system

        kwargs: dict = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system_param,
            "messages": messages,
        }
        output_config: dict = {}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        if effort is not None:
            output_config["effort"] = effort
        if output_config:
            kwargs["output_config"] = output_config
        if thinking:
            kwargs["thinking"] = {"type": "adaptive"}

        use_stream = thinking or max_tokens >= 8192
        if use_stream:
            with self._client.messages.stream(**kwargs) as stream:
                message = stream.get_final_message()
        else:
            message = self._client.messages.create(**kwargs)

        self.usage.add_message(message, model)
        stop = getattr(message, "stop_reason", "end_turn")
        if stop == "refusal":
            raise LLMRefusalError("model refused the request")
        if stop == "max_tokens":
            raise LLMTruncatedError("response truncated at max_tokens")

        parts = [
            block.text
            for block in message.content
            if getattr(block, "type", None) == "text"
        ]
        return "".join(parts)


def _is_retryable(exc: Exception) -> bool:
    """Transient zen-gateway failures worth a second try."""
    try:
        import openai
    except ImportError:                         # pragma: no cover
        return False
    return isinstance(exc, (
        openai.InternalServerError,             # 5xx incl. upstream flakes
        openai.RateLimitError,
        openai.APITimeoutError,
        openai.APIConnectionError,
    )) or "429" in str(exc)


def _is_rate_limit(exc: Exception) -> bool:
    """Free-tier quota errors: the window is minutes, so retries must
    wait minute-scale (a 2s retry just burns attempts)."""
    if "429" in str(exc):
        return True
    try:
        import openai
        return isinstance(exc, openai.RateLimitError)
    except ImportError:                         # pragma: no cover
        return False


def _is_daily_quota_exhausted(exc: Exception) -> bool:
    """Zen's FreeUsageLimitError means the ~200-request daily free pool is
    gone (rolling 24h window -- github issues #33318/#16844). No seconds-
    or minutes-scale retry can help; fail fast with a clear diagnosis."""
    return "FreeUsageLimitError" in str(exc)


# Minute-scale waits for 429 FreeUsageLimitError (per-minute quota resets
# on the minute boundary; seconds-scale backoff never survives it).
RATE_LIMIT_DELAYS = (20.0, 45.0)


class OpenCodeClient:
    """OpenAI-compatible backend (opencode zen free tier).

    Accepts the ClaudeClient keyword surface unchanged: `thinking`,
    `effort`, and `cache_system` are accepted and ignored -- zen models
    expose reasoning separately and bill nothing on this tier.
    """

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 client=None, *, tool_transport: ToolTransport | None = None):
        import openai                       # lazy: optional provider dep
        self.usage = UsageLedger()
        resolved_base_url = base_url or os.getenv(
            "TEXT2SQL_OPENCODE_BASE_URL", OPENCODE_DEFAULT_BASE_URL
        )
        resolved_api_key = api_key or os.getenv("OPENCODE_API_KEY", "")
        if client is not None:
            self._client = client
        else:
            self._client = openai.OpenAI(
                base_url=resolved_base_url,
                api_key=resolved_api_key,
            )
        self._tool_transport = tool_transport
        if self._tool_transport is None and client is None:
            self._tool_transport = _openai_tool_transport(
                api_key=resolved_api_key, base_url=resolved_base_url
            )

    # ------------------------------------------------------------------ #
    def generate_json(self, *, model: str, system: str,
                      messages: list[dict], json_schema: dict | None = None,
                      max_tokens: int = 4096, thinking: bool = True,
                      effort: str | None = None,
                      cache_system: bool = True) -> dict:
        text = self._complete(model=model, system=system, messages=messages,
                              max_tokens=max_tokens, json_schema=json_schema)
        try:
            return json.loads(_strip_fences(text))
        except json.JSONDecodeError as exc:
            raise LLMBadJSONError(f"model returned invalid JSON: {exc}: {text[:200]!r}") from exc

    def generate_text(self, *, model: str, system: str,
                      messages: list[dict], max_tokens: int = 2048,
                      effort: str | None = None,
                      cache_system: bool = True) -> str:
        return self._complete(model=model, system=system, messages=messages,
                              max_tokens=max_tokens, json_schema=None)

    def generate_tools(self, *, model: str, system: str,
                       messages: list[dict], tools: list[dict],
                       max_tokens: int = 2048,
                       timeout_s: float = 120) -> ToolResponse:
        """Make one bounded OpenAI-compatible native-tool decision."""
        _validate_tool_request(tools, timeout_s)
        kwargs = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                *[_plain(message) for message in messages],
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": tool["parameters"],
                    },
                }
                for tool in tools
            ],
            "timeout": timeout_s,
        }
        if self._tool_transport is None:
            raise LLMError(
                "custom OpenAI-compatible clients require an async "
                "tool_transport for cancellable native tool calls"
            )
        try:
            response = _run_tool_transport(self._tool_transport, kwargs, timeout_s)
        except _ToolDeadlineExceeded as exc:
            raise LLMError(
                f"OpenAI-compatible tool request deadline exceeded after {timeout_s:g}s"
            ) from exc
        except Exception as exc:                 # noqa: BLE001
            raise _normalize_tool_error("OpenAI-compatible", model, exc) from exc

        usage = _field(response, "usage")
        self.usage.record(
            model=model,
            input_tokens=int(_field(usage, "prompt_tokens", 0) or 0),
            output_tokens=int(_field(usage, "completion_tokens", 0) or 0),
        )
        choices = _field(response, "choices", []) or []
        if not choices or _field(choices[0], "message") is None:
            raise LLMError("OpenAI-compatible provider returned no assistant message")
        choice = choices[0]
        message = _field(choice, "message")
        refusal = _field(message, "refusal")
        if refusal:
            raise LLMRefusalError(f"model refused the tool request: {refusal}")
        if _field(choice, "finish_reason") == "length":
            raise LLMTruncatedError("tool response truncated at max_tokens")

        replay = _plain(message)
        if not isinstance(replay, dict):
            raise LLMError("OpenAI-compatible provider returned a malformed assistant message")
        replay.setdefault("role", "assistant")
        calls: list[ToolCall] = []
        for raw_call in (_field(message, "tool_calls", []) or []):
            call_id = _field(raw_call, "id")
            function = _field(raw_call, "function")
            name = _field(function, "name")
            if not isinstance(call_id, str) or not isinstance(name, str):
                raise LLMError(
                    "OpenAI-compatible provider returned a malformed tool call without id/name"
                )
            calls.append(ToolCall(
                id=call_id,
                name=name,
                arguments=_tool_arguments(_field(function, "arguments", "")),
            ))
        return ToolResponse(calls=calls, message=replay)

    # ------------------------------------------------------------------ #
    def _create(self, kwargs: dict, attempts: int = 3) -> object:
        """create() with retry over transient gateway failures and empty
        content (free-tier upstreams flake under load)."""
        import time
        delays = (2.0, 6.0)
        last: Exception | str = "unknown"
        for i in range(attempts):
            try:
                resp = self._client.chat.completions.create(**kwargs)
                # gateway occasionally returns 200 with a null choice/message
                choice = resp.choices[0] if getattr(resp, "choices", None) else None
                msg = getattr(choice, "message", None)
                if msg is not None and (msg.content or "").strip():
                    return resp
                last = "empty content from model"
            except Exception as exc:                # noqa: BLE001
                if _is_daily_quota_exhausted(exc):
                    raise QuotaExhaustedError(
                        "daily free quota exhausted (FreeUsageLimitError): "
                        "the zen free pool refills on a rolling 24h window; "
                        "rerun after the reset instead of retrying") from exc
                if not _is_retryable(exc):
                    raise
                last = exc
                if _is_rate_limit(exc):
                    delays = RATE_LIMIT_DELAYS     # quota resets on the minute
            if i < attempts - 1:
                time.sleep(delays[min(i, len(delays) - 1)])
        raise LLMError(f"request failed after {attempts} attempts: {last}")

    def _complete(self, *, model: str, system: str, messages: list[dict],
                  max_tokens: int, json_schema: dict | None) -> str:
        kwargs: dict = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "strict": True,
                                "schema": json_schema},
            }

        resp = self._create(kwargs)
        u = getattr(resp, "usage", None)
        g = lambda name: int(getattr(u, name, 0) or 0)          # noqa: E731
        self.usage.record(model=model, input_tokens=g("prompt_tokens"),
                          output_tokens=g("completion_tokens"))

        choice = resp.choices[0]
        msg = choice.message
        if getattr(msg, "refusal", None):
            raise LLMRefusalError(f"model refused the request: {msg.refusal}")
        if choice.finish_reason == "length":
            raise LLMTruncatedError("response truncated at max_tokens")
        content = msg.content or ""
        logger.debug("zen %s finish=%s len=%d", model, choice.finish_reason,
                     len(content))
        return content


def make_client(config) :
    """Build the backend selected by config.provider."""
    if config.provider == "opencode":
        return OpenCodeClient(base_url=config.opencode_base_url)
    return ClaudeClient()
