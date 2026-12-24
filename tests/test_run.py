"""Tests of "radar run", which starts the other commands one after another."""

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from radar import cli, fetch, notify
from radar.config import ConfigError

STEPS = ["collect", "analyze", "digest", "report"]
KEYS = ["RADAR_ANTHROPIC_API_KEY", "RADAR_TELEGRAM_BOT_TOKEN", "RADAR_TELEGRAM_CHAT_ID"]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Replace the four commands. The list shows which ones were started."""
    calls: list[tuple[str, bool]] = []
    for name in STEPS:
        # "name=name" keeps the name of this round of the loop.
        monkeypatch.setattr(cli, name, lambda dry_run, name=name: calls.append((name, dry_run)))
    for key in KEYS:
        monkeypatch.setenv(key, "fake")
    return calls


def test_all_steps_run_in_order(started: list[tuple[str, bool]]) -> None:
    result = CliRunner().invoke(cli.app, ["run"])
    assert result.exit_code == 0
    assert started == [(name, False) for name in STEPS]


@pytest.mark.parametrize("broken", STEPS)
def test_failed_step_does_not_stop_the_others(
    broken: str, started: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(dry_run: bool) -> None:
        started.append((broken, dry_run))
        raise typer.Exit(1)

    monkeypatch.setattr(cli, broken, fail)
    result = CliRunner().invoke(cli.app, ["run"])
    assert [name for name, _ in started] == STEPS
    assert result.exit_code == 1
    assert f"Failed: {broken}\n" in result.output


@pytest.mark.parametrize("error", [ConfigError("the price is unknown"), OSError("disk is full")])
def test_unexpected_error_does_not_stop_the_others(
    error: Exception, started: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(dry_run: bool) -> None:
        raise error

    monkeypatch.setattr(cli, "analyze", fail)
    result = CliRunner().invoke(cli.app, ["run"])
    assert [name for name, _ in started] == ["collect", "digest", "report"]
    assert result.exit_code == 1
    assert str(error) in result.output
    assert "Failed: analyze\n" in result.output


@pytest.mark.parametrize("missing", KEYS)
def test_missing_key_stops_before_the_first_step(
    missing: str, started: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(missing)
    result = CliRunner().invoke(cli.app, ["run"])
    assert f"{missing} is missing" in str(result.exception)
    assert started == []


def test_dry_run_of_the_real_steps_needs_no_keys_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("dry run must not do this")

    monkeypatch.setattr(fetch, "new_client", forbidden)
    monkeypatch.setattr(cli, "new_client", forbidden)
    monkeypatch.setattr(notify, "send_message", forbidden)
    Path("sources.toml").write_text(
        '[[sources]]\nname = "One"\nurl = "https://one.example/feed"\ndomains = ["one.example"]\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(cli.app, ["run", "--dry-run"])
    assert result.exit_code == 0
    assert "One: would request https://one.example/feed" in result.output
    assert "Would send 0 items to claude-sonnet-5-6" in result.output
    assert "Would send 0 stories" in result.output
    assert "Would write 0 stories" in result.output
    assert [path.name for path in Path().iterdir()] == ["sources.toml"]
