import logging
import time

import httpx
import pytest
from pydantic import SecretStr

from radar.config import Settings
from radar.logsafe import HIDDEN, hide_secrets, setup_logging

# Fake values, built from parts so that secret scanners do not report this file.
FAKE_CLAUDE_KEY = "sk-ant-" + "a1B2" * 10
FAKE_TELEGRAM_TOKEN = "123456789" + ":" + "Ab3_" * 9


def test_known_secret_is_hidden() -> None:
    assert hide_secrets("chat is 987654", ["987654"]) == f"chat is {HIDDEN}"


def test_empty_secret_changes_nothing() -> None:
    assert hide_secrets("normal text", [""]) == "normal text"


def test_longer_secret_is_hidden_completely() -> None:
    assert hide_secrets("value abc-123", ["abc", "abc-123"]) == f"value {HIDDEN}"


@pytest.mark.parametrize(
    "secret",
    [FAKE_CLAUDE_KEY, FAKE_TELEGRAM_TOKEN, FAKE_TELEGRAM_TOKEN.replace(":", "%3A")],
)
def test_unknown_keys_are_found_by_their_shape(secret: str) -> None:
    assert secret not in hide_secrets(f"before {secret} after", [])


def test_georgian_text_and_normal_links_do_not_change() -> None:
    text = "ახალი ამბავი 2026-12-24 12:30:45 https://example.com/news/123456"
    assert hide_secrets(text, []) == text


def test_httpx_log_does_not_show_the_telegram_token(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging()
    # MockTransport answers without using the network.
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport) as client:
        client.post(f"https://api.telegram.org/bot{FAKE_TELEGRAM_TOKEN}/sendMessage")

    log = capsys.readouterr().err
    assert "api.telegram.org" in log  # httpx did write the URL
    assert HIDDEN in log
    assert FAKE_TELEGRAM_TOKEN not in log


def test_error_traceback_does_not_show_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    setup_logging(Settings(telegram_chat_id=SecretStr("987654")))
    try:
        raise ValueError(f"failed with {FAKE_CLAUDE_KEY} in chat 987654")
    except ValueError:
        logging.exception("Something broke")

    log = capsys.readouterr().err
    assert "ValueError" in log
    assert FAKE_CLAUDE_KEY not in log
    assert "987654" not in log


def test_control_characters_do_not_reach_the_terminal(capsys: pytest.CaptureFixture[str]) -> None:
    # The site chooses the "reason phrase", and httpx writes it to the log.
    setup_logging()
    reason = {"reason_phrase": b"OK \x1b]52;c;AAAA\x07"}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, extensions=reason))
    with httpx.Client(transport=transport) as client:
        client.get("https://news.example/")
    log = capsys.readouterr().err
    assert "OK" in log and "52;c;AAAA" in log
    assert "\x1b" not in log and "\x07" not in log
    assert hide_secrets("a\tb\nc \u202e", []) == "a\tb\nc \ufffd"


def test_long_line_of_numbers_is_checked_quickly() -> None:
    start = time.monotonic()
    hide_secrets("1" * 100_000, [])
    assert time.monotonic() - start < 2
