"""Hides secrets in log messages and errors.

The Telegram token is part of the request URL, and httpx writes every URL to the
log. So we clean the finished text of each log line just before it is written.
"""

import logging
import re

from radar.config import Settings

HIDDEN = "[HIDDEN]"

# A news site can put these characters into its answer. They could change the terminal or
# reverse the text. New lines and tabs are fine.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

# These patterns catch keys even if they are not the ones from our .env file.
SECRET_PATTERNS = [
    # Claude API key: sk-ant-...
    re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
    # Telegram bot token: numbers, a colon (or %3A inside a URL), then a long code
    # "(?<!\d)" and "{6,20}": without them, a line of 100,000 numbers takes half a minute.
    re.compile(r"(?<!\d)\d{6,20}(?::|%3A)[A-Za-z0-9_-]{30,}", re.IGNORECASE),
]


def hide_secrets(text: str, secrets: list[str]) -> str:
    """Replace the known secrets, everything that looks like a key, and control characters."""
    text = CONTROL_CHARACTERS.sub("\ufffd", text)
    # Longest first: if one secret is part of another, no piece of it is left.
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:  # replacing an empty string would damage the whole text
            text = text.replace(secret, HIDDEN)
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(HIDDEN, text)
    return text


class SafeFormatter(logging.Formatter):
    """A normal log formatter that cleans the text at the end."""

    def __init__(self, secrets: list[str]) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self.secrets = secrets

    def format(self, record: logging.LogRecord) -> str:
        # The finished text also includes the error traceback, if there is one.
        return hide_secrets(super().format(record), self.secrets)


def get_secrets(settings: Settings) -> list[str]:
    """Return the values that must never be shown."""
    values = (settings.anthropic_api_key, settings.telegram_bot_token, settings.telegram_chat_id)
    return [value.get_secret_value().strip() for value in values]


def setup_logging(settings: Settings | None = None) -> None:
    """Send all logs, including those of httpx, through SafeFormatter."""
    secrets = get_secrets(settings) if settings is not None else []

    handler = logging.StreamHandler()  # writes to stderr
    handler.setFormatter(SafeFormatter(secrets))
    # force=True removes older handlers, which would not hide anything.
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
