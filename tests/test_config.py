from pathlib import Path
from typing import get_args

import pytest
from pydantic import SecretStr

from radar.config import ConfigError, load_settings, load_sources, require_secret
from radar.fetch import is_allowed_url
from radar.models import Topic
from radar.words import TOPIC_NAMES

PROJECT_FOLDER = Path(__file__).parent.parent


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


def test_real_sources_file_is_correct() -> None:
    sources = load_sources(PROJECT_FOLDER / "sources.toml")
    assert len(sources) >= 3
    for source in sources:
        assert is_allowed_url(source.url, source.domains)


@pytest.mark.parametrize("text", ["", "sources = []", "[[sources]]\nname = 'x'", "not toml"])
def test_wrong_sources_file_gives_clear_error(text: str) -> None:
    Path("sources.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="sources.toml"):
        load_sources(Path("sources.toml"))


def test_missing_sources_file_gives_clear_error() -> None:
    with pytest.raises(ConfigError, match="was not found"):
        load_sources(Path("sources.toml"))


# --- The topic filter ---


def test_all_topics_are_shown_by_default() -> None:
    assert load_settings().topics == list(get_args(Topic))
    assert list(TOPIC_NAMES.values()) == list(get_args(Topic))  # every topic has a name


def test_example_file_shows_all_topics() -> None:
    example = (PROJECT_FOLDER / ".env.example").read_text(encoding="utf-8")
    Path(".env").write_text(example, encoding="utf-8")
    assert load_settings().topics == list(get_args(Topic))


def test_topics_are_read_from_env_file() -> None:
    Path(".env").write_text("RADAR_TOPICS=technology, Sport,world\n", encoding="utf-8")
    assert load_settings().topics == ["ტექნოლოგია", "სპორტი", "მსოფლიო"]


@pytest.mark.parametrize("value", ["sport,my-fake-key", "sport,", "", "sport;world", "სპორტი"])
def test_unknown_topic_gives_clear_error_without_the_value(value: str) -> None:
    Path(".env").write_text(f"RADAR_TOPICS={value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="RADAR_TOPICS: .*unknown. Use: politics, ") as caught:
        load_settings()
    assert "my-fake-key" not in str(caught.value)
