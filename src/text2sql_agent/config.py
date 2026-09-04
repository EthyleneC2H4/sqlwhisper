"""Agent configuration: defaults, .env loading, and environment overrides."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Mapping

from pydantic import BaseModel, Field


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader: KEY=VALUE lines, '#' comments, blank lines skipped.

    Never overrides variables already present in the environment.
    """
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key:
            os.environ.setdefault(key, value.strip())


def has_api_key() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def has_provider_key(provider: str) -> bool:
    """Key check matching the selected backend."""
    if provider == "opencode":
        return bool(os.getenv("OPENCODE_API_KEY"))
    return has_api_key()


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"invalid boolean: {value!r}")


class AgentConfig(BaseModel):
    """Central configuration for the Text2SQL pipeline."""

    # Artifact paths
    db_path: Path = Path("data/ecommerce.db")
    catalog_path: Path = Path("data/catalog.json")
    glossary_path: Path = Path("data/glossary.md")
    few_shot_path: Path = Path("data/few_shot.jsonl")
    learnings_path: Path = Path("data/learnings.jsonl")

    # Backend selection: "anthropic" (default) or "opencode" (OpenAI-
    # compatible free-tier gateway; key in OPENCODE_API_KEY).
    provider: Literal["anthropic", "opencode"] = "anthropic"
    opencode_base_url: str = "https://opencode.ai/zen/v1"

    # Models (see research/05; main generation quality-first, fast model for light stages)
    main_model: str = "claude-opus-5"
    fast_model: str = "claude-haiku-4.5"
    max_gen_tokens: int = Field(default=16384, ge=1024)
    max_summary_tokens: int = 2048

    # Self-correction loop (research consensus: >3 attempts causes over-correction)
    max_total_attempts: int = Field(default=3, ge=1)
    repair_on_empty_result: bool = True

    # Execution safety
    query_timeout_s: float = 30.0
    max_rows: int = Field(default=200, ge=1)
    always_limit: bool = True

    # Context assembly
    few_shot_k: int = 3
    full_schema_column_budget: int = 50  # at or below this, inject the whole schema
    enable_thinking: bool = True
    enable_learning: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AgentConfig:
        """Build a config from environment variables (falls back to process env)."""
        src = dict(os.environ if env is None else env)
        data: dict = {}
        mapping = {
            "TEXT2SQL_PROVIDER": "provider",
            "TEXT2SQL_OPENCODE_BASE_URL": "opencode_base_url",
            "TEXT2SQL_MAIN_MODEL": "main_model",
            "TEXT2SQL_FAST_MODEL": "fast_model",
            "TEXT2SQL_DB_PATH": "db_path",
            "TEXT2SQL_CATALOG_PATH": "catalog_path",
            "TEXT2SQL_GLOSSARY_PATH": "glossary_path",
            "TEXT2SQL_FEWSHOT_PATH": "few_shot_path",
            "TEXT2SQL_LEARNINGS_PATH": "learnings_path",
            "TEXT2SQL_MAX_ATTEMPTS": ("max_total_attempts", int),
            "TEXT2SQL_MAX_ROWS": ("max_rows", int),
            "TEXT2SQL_MAX_GEN_TOKENS": ("max_gen_tokens", int),
            "TEXT2SQL_QUERY_TIMEOUT_S": ("query_timeout_s", float),
            "TEXT2SQL_FEW_SHOT_K": ("few_shot_k", int),
            "TEXT2SQL_ENABLE_LEARNING": ("enable_learning", _parse_bool),
        }
        for var, field in mapping.items():
            raw = src.get(var)
            if raw is None or raw == "":
                continue
            if isinstance(field, tuple):
                name, caster = field
                try:
                    data[name] = caster(raw)
                except ValueError:
                    continue  # ignore malformed values, keep default
            else:
                data[field] = raw
        return cls(**data)

    @classmethod
    def load(cls) -> AgentConfig:
        """Load .env then apply environment overrides."""
        load_dotenv()
        return cls.from_env()
