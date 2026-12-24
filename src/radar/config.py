"""Settings: read from the .env file or from environment variables.

Every name starts with RADAR_. Without this prefix, a general ANTHROPIC_API_KEY
that is already set on the computer could be used by mistake.
"""

import tomllib
from pathlib import Path
from typing import Annotated, get_args

from pydantic import BeforeValidator, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from radar.models import Source, Topic
from radar.words import TOPIC_NAMES


class ConfigError(Exception):
    """A problem in the settings that the user can fix."""


def read_topics(text: str) -> list[Topic]:
    """Turn "sport, culture" into our topics. A wrong name is an error, so no news is lost."""
    topics = []
    for number, name in enumerate(text.split(","), start=1):
        topic = TOPIC_NAMES.get(name.strip().lower())
        if topic is None:
            # The wrong name itself is not repeated: it could be a key in the wrong line.
            raise ValueError(f"name {number} in the list is unknown. Use: {', '.join(TOPIC_NAMES)}")
        topics.append(topic)
    return topics


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="RADAR_",
        extra="ignore",
        # Do not repeat the wrong value in error messages: it could be a key.
        hide_input_in_errors=True,
    )

    # SecretStr shows "**********" when it is printed.
    # The default is empty because some commands work without any keys.
    anthropic_api_key: SecretStr = SecretStr("")
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: SecretStr = SecretStr("")

    claude_model: str = "claude-sonnet-5-6"
    daily_budget_usd: float = Field(default=0.50, gt=0, allow_inf_nan=False)
    max_items_per_run: int = Field(default=20, gt=0)
    # The topics in the digest and in the report. All topics are still analysed and stored.
    # NoDecode: the value is plain text with commas, not JSON.
    topics: Annotated[list[Topic], NoDecode, BeforeValidator(read_topics)] = Field(
        default=list(get_args(Topic)), validate_default=False
    )

    sources_file: Path = Path("sources.toml")
    database_file: Path = Path("data/radar.db")
    report_file: Path = Path("reports/report.html")
    sample_file: Path = Path("evals/sample.json")
    predictions_file: Path = Path("evals/predictions.json")


def load_settings() -> Settings:
    """Read the settings, or stop with a message that names the wrong ones."""
    try:
        return Settings()
    except ValidationError as error:
        problems = []
        for item in error.errors():
            name = "RADAR_" + str(item["loc"][0]).upper()
            problems.append(f"{name}: {item['msg']}")
        # "from None" hides the original error, so its details are not printed.
        raise ConfigError("Wrong settings in .env: " + "; ".join(problems)) from None


def load_sources(path: Path) -> list[Source]:
    """Read the list of news sources from sources.toml."""
    try:
        with path.open("rb") as file:
            sources = [Source(**entry) for entry in tomllib.load(file)["sources"]]
    except FileNotFoundError:
        raise ConfigError(f"{path} was not found. Run radar in the project folder.") from None
    except (tomllib.TOMLDecodeError, KeyError, TypeError, ValidationError) as error:
        raise ConfigError(f"Cannot read {path}: {error}") from None
    if not sources:
        raise ConfigError(f"{path} has no sources.")
    return sources


def require_secret(value: SecretStr, name: str) -> str:
    """Return the real text of a secret, or stop if it is empty.

    Example: require_secret(settings.anthropic_api_key, "RADAR_ANTHROPIC_API_KEY")
    """
    text = value.get_secret_value().strip()
    if not text:
        raise ConfigError(f"{name} is missing. Add it to the .env file (see .env.example).")
    return text
