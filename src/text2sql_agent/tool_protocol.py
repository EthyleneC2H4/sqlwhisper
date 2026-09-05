"""Provider-neutral native tool-call response types."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ToolCall:
    """One model-requested tool invocation.

    Invalid JSON remains a raw string so the runtime can return a useful tool
    error to the model instead of losing the attempted call at this boundary.
    """

    id: str
    name: str
    arguments: dict | str


@dataclass
class ToolResponse:
    """Tool calls plus the provider message required for faithful replay."""

    calls: list[ToolCall]
    message: dict = field(repr=False)
