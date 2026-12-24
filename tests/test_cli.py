import io

import pytest
import typer
from typer.testing import CliRunner

from radar import cli
from radar.config import ConfigError

FAKE_CLAUDE_KEY = "sk-ant-" + "a1B2" * 10


def test_help_works() -> None:
    result = CliRunner().invoke(cli.app, ["--help"])
    assert result.exit_code == 0
    assert "Georgian news" in result.output


def test_version_works() -> None:
    result = CliRunner().invoke(cli.app, ["--version"])
    assert result.exit_code == 0
    assert result.output.startswith("radar ")


def run_main_with_error(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run main() with a small test app whose only command fails."""
    test_app = typer.Typer(pretty_exceptions_enable=False)

    @test_app.command()
    def fail() -> None:
        raise error

    monkeypatch.setattr(cli, "app", test_app)
    monkeypatch.setattr("sys.argv", ["radar"])
    with pytest.raises(SystemExit) as caught:
        cli.main()
    assert caught.value.code == 1


def test_config_error_is_short_and_clear(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_main_with_error(ConfigError("KEY is missing"), monkeypatch)
    assert capsys.readouterr().err == "Error: KEY is missing\n"


def test_config_error_does_not_show_a_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_main_with_error(ConfigError(f"{FAKE_CLAUDE_KEY} was not found"), monkeypatch)
    assert capsys.readouterr().err == "Error: [HIDDEN] was not found\n"


def test_unexpected_error_does_not_show_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_main_with_error(RuntimeError(f"bad key {FAKE_CLAUDE_KEY}"), monkeypatch)
    log = capsys.readouterr().err
    assert "RuntimeError" in log
    assert FAKE_CLAUDE_KEY not in log


def test_georgian_text_can_go_to_a_windows_file(monkeypatch: pytest.MonkeyPatch) -> None:
    file = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(file, encoding="cp1252"))
    monkeypatch.setattr(cli, "app", lambda: print("ამბავი", flush=True))
    cli.main()
    assert file.getvalue().decode().strip() == "ამბავი"
