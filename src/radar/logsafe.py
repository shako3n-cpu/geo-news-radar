"""Hides secrets in log messages and errors.

The Telegram token is part of the request URL, and httpx writes every URL to the
log. So we clean the finished text of each log line just before it is written.
"""

import logging
import re

from radar.config import Settings

HIDDEN = "[HIDDEN]"

# These patterns catch keys even if they are not the ones from our .env file.
SECRET_PATTERNS = [
    # Claude API key: sk-ant-...
    re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
    # Telegram bot token: numbers, a colon (or %3A inside a URL), then a long code
    re.compile(r"\d{6,}(?::|%3A)[A-Za-z0-9_-]{30,}", re.IGNORECASE),
]


def hide_secrets(text: str, secrets: list[str]) -> str:
    """Replace the known secrets, and everything that looks like a key."""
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


def setup_logging(settings: Settings | None = None) -> None:
    """Send all logs, including those of httpx, through SafeFormatter."""
    secrets = []
    if settings is not None:
        for value in (
            settings.anthropic_api_key,
            settings.telegram_bot_token,
            settings.telegram_chat_id,
        ):
            secrets.append(value.get_secret_value().strip())

    handler = logging.StreamHandler()  # writes to stderr
    handler.setFormatter(SafeFormatter(secrets))
    # force=True removes older handlers, which would not hide anything.
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
