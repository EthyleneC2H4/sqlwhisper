import os

import pytest

from text2sql_agent.config import AgentConfig, load_dotenv


def test_defaults():
    cfg = AgentConfig()
    assert cfg.main_model == "claude-opus-5"
    assert cfg.fast_model == "claude-haiku-4.5"
    assert cfg.max_total_attempts == 3
    assert cfg.always_limit is True
    assert cfg.max_rows == 200
    assert cfg.query_timeout_s == 30.0
    assert cfg.few_shot_k == 3
    assert cfg.enable_thinking is True
    assert cfg.enable_learning is True


def test_from_env_overrides():
    cfg = AgentConfig.from_env(
        {
            "TEXT2SQL_MAIN_MODEL": "claude-sonnet-5",
            "TEXT2SQL_FAST_MODEL": "claude-haiku-4.5",
            "TEXT2SQL_MAX_ATTEMPTS": "2",
            "TEXT2SQL_MAX_ROWS": "50",
            "TEXT2SQL_DB_PATH": "/tmp/some.db",
        }
    )
    assert cfg.main_model == "claude-sonnet-5"
    assert cfg.max_total_attempts == 2
    assert cfg.max_rows == 50
    assert str(cfg.db_path) == "/tmp/some.db"


def test_from_env_ignores_garbage():
    cfg = AgentConfig.from_env({"TEXT2SQL_MAX_ATTEMPTS": "not-a-number"})
    assert cfg.max_total_attempts == 3


def test_from_env_empty_is_default():
    cfg = AgentConfig.from_env({})
    assert cfg.main_model == "claude-opus-5"
    assert cfg.max_rows == 200


@pytest.mark.parametrize("raw, expected", [
    ("true", True), ("TRUE", True), ("1", True), ("yes", True), ("on", True),
    ("false", False), ("FALSE", False), ("0", False), ("no", False), ("off", False),
])
def test_from_env_parses_enable_learning_boolean_values(raw, expected):
    cfg = AgentConfig.from_env({"TEXT2SQL_ENABLE_LEARNING": raw})
    assert cfg.enable_learning is expected


@pytest.mark.parametrize("raw", ["sometimes", "2", ""])
def test_from_env_ignores_invalid_enable_learning_boolean(raw):
    cfg = AgentConfig.from_env({"TEXT2SQL_ENABLE_LEARNING": raw})
    assert cfg.enable_learning is True


def test_load_dotenv_does_not_override_existing(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("FOO_TEST=from_file\n# comment\n\nBAR_TEST=x=y\n", encoding="utf-8")
    monkeypatch.setenv("FOO_TEST", "already")
    load_dotenv(f)
    assert os.environ["FOO_TEST"] == "already"
    assert os.environ["BAR_TEST"] == "x=y"


def test_has_api_key(monkeypatch):
    from text2sql_agent.config import has_api_key

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert has_api_key() is True
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert has_api_key() is False
