from pathlib import Path

import pytest
from pydantic import SecretStr

from radar.config import ConfigError, load_settings, require_secret


def test_defaults_work_without_env_file() -> None:
    settings = load_settings()
    assert settings.claude_model == "claude-sonnet-5-6"
    assert settings.daily_budget_usd == 0.50
    assert settings.anthropic_api_key.get_secret_value() == ""


def test_values_are_read_from_env_file() -> None:
    Path(".env").write_text(
        "RADAR_ANTHROPIC_API_KEY=my-fake-key\nRADAR_DAILY_BUDGET_USD=0.25\n", encoding="utf-8"
    )
    settings = load_settings()
    assert settings.anthropic_api_key.get_secret_value() == "my-fake-key"
    assert settings.daily_budget_usd == 0.25


def test_general_anthropic_key_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-of-another-project")
    assert load_settings().anthropic_api_key.get_secret_value() == ""


def test_secrets_are_hidden_when_settings_are_printed() -> None:
    Path(".env").write_text("RADAR_TELEGRAM_BOT_TOKEN=my-fake-token\n", encoding="utf-8")
    settings = load_settings()
    assert "my-fake-token" not in repr(settings)
    assert "my-fake-token" not in str(settings)


@pytest.mark.parametrize("value", ["my-fake-key", "0", "-1"])
def test_wrong_budget_gives_clear_error_without_the_value(value: str) -> None:
    Path(".env").write_text(f"RADAR_DAILY_BUDGET_USD={value}\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_settings()
    assert "RADAR_DAILY_BUDGET_USD" in str(caught.value)
    assert "my-fake-key" not in str(caught.value)


@pytest.mark.parametrize("value", ["", "   "])
def test_missing_secret_stops_with_clear_error(value: str) -> None:
    with pytest.raises(ConfigError, match="RADAR_ANTHROPIC_API_KEY is missing"):
        require_secret(SecretStr(value), "RADAR_ANTHROPIC_API_KEY")


def test_existing_secret_is_returned() -> None:
    assert require_secret(SecretStr(" my-fake-key "), "ANY_NAME") == "my-fake-key"
