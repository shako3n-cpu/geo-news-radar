"""Tests of the automatic runs: the log file, the lock and the Windows scripts."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from radar import cli, scheduled

SCRIPTS = Path(__file__).parent.parent / "scripts"

# Invented values. They are put together here, so that no key scanner takes them for real ones.
CLAUDE_KEY = "sk-ant-" + "a1B2" * 10
TELEGRAM_TOKEN = "123456789" + ":" + "Ab3_" * 9
CHAT_ID = "-100" + "5550001112"
SECRETS = [CLAUDE_KEY, TELEGRAM_TOKEN, CHAT_ID]
ENV_TEXT = (
    f"RADAR_ANTHROPIC_API_KEY={CLAUDE_KEY}\n"
    f"RADAR_TELEGRAM_BOT_TOKEN={TELEGRAM_TOKEN}\n"
    f"RADAR_TELEGRAM_CHAT_ID={CHAT_ID}\n"
)


@pytest.fixture(autouse=True)
def env_file(clean_environment: None) -> Path:
    """Make a .env file with invented keys in the empty folder of the test."""
    path = Path(".env")
    path.write_text(ENV_TEXT, encoding="utf-8")
    return path


def replace_steps(monkeypatch: pytest.MonkeyPatch, step: Callable[[], None]) -> None:
    """Start this function instead of each of the four real steps."""
    for name in ("collect", "analyze", "digest", "report"):
        monkeypatch.setattr(cli, name, lambda dry_run: step())


def run_scheduled(*options: str) -> tuple[int, str]:
    """Do one automatic run. Return its exit code and the text of the log."""
    with pytest.MonkeyPatch.context() as patch, pytest.raises(SystemExit) as stop:
        patch.setattr(sys, "argv", ["radar-scheduled", *options])
        scheduled.main()
    return int(stop.value.code or 0), scheduled.LOG_FILE.read_text(encoding="utf-8")


def check_no_secrets(log: str) -> None:
    for secret in SECRETS:
        assert secret not in log


def test_output_goes_to_the_log_file(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    replace_steps(monkeypatch, lambda: print("ახალი ამბავი"))
    code, log = run_scheduled()
    assert code == 0
    assert log.count("ახალი ამბავი") == 4
    assert "=== Started" in log
    assert "exit code 0" in log
    assert capfd.readouterr().out == ""


def test_log_file_has_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    def step() -> None:
        print("sent to", CHAT_ID)
        print(CLAUDE_KEY[:15], end="")  # a key that arrives in two pieces
        print(CLAUDE_KEY[15:])
        raise OSError(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage")

    replace_steps(monkeypatch, step)
    code, log = run_scheduled()
    assert code == 1
    assert "sent to [HIDDEN]" in log
    assert "Traceback" in log
    check_no_secrets(log)


def test_unreadable_env_file_starts_nothing_and_shows_no_secrets(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[bool] = []
    replace_steps(monkeypatch, lambda: started.append(True))
    env_file.write_text(ENV_TEXT, encoding="utf-16")  # some editors save files like this
    code, log = run_scheduled()
    assert code == 1
    assert started == []
    assert "Cannot read .env" in log
    assert "Traceback" not in log
    check_no_secrets(log)


@pytest.mark.parametrize("error_type", [PermissionError, UnicodeError, RuntimeError])
def test_details_of_an_env_error_are_not_in_the_log(
    error_type: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise error_type(ENV_TEXT)  # the worst case: the error repeats the whole file

    monkeypatch.setattr(scheduled, "load_settings", fail)
    code, log = run_scheduled()
    assert code == 1
    assert "Cannot read .env" in log
    assert "RADAR_" not in log
    check_no_secrets(log)


def test_wrong_setting_is_named_without_its_value(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[bool] = []
    replace_steps(monkeypatch, lambda: started.append(True))
    # The chat ID is in the wrong line. No pattern can recognise it.
    env_file.write_text(f"{ENV_TEXT}RADAR_DAILY_BUDGET_USD={CHAT_ID}\n", encoding="utf-8")
    code, log = run_scheduled()
    assert code == 1
    assert started == []
    assert "RADAR_DAILY_BUDGET_USD" in log
    check_no_secrets(log)


def test_options_are_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """--dry-run must never start a paid run."""
    plans: list[bool] = []
    for name in ("collect", "analyze", "digest", "report"):
        monkeypatch.setattr(cli, name, lambda dry_run: plans.append(dry_run))
    assert run_scheduled("--dry-run")[0] == 0
    assert plans == [True] * 4


def test_log_has_a_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduled, "MAX_LOG_BYTES", 5_000)
    replace_steps(monkeypatch, lambda: print("ა" * 10_000 + "\n" + "text\n" * 2_000))
    for _ in range(3):
        assert run_scheduled()[0] == 0
    files = sorted(Path("data").glob("*.log"))
    assert [file.name for file in files] == ["radar.log", "radar.old.log"]
    assert all(file.stat().st_size <= 5_000 for file in files)


def test_log_that_cannot_be_moved_does_not_stop_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(path: Path) -> None:
        raise PermissionError("the file is open")

    monkeypatch.setattr(scheduled, "make_room", fail)
    replace_steps(monkeypatch, lambda: None)
    code, log = run_scheduled()
    assert code == 0
    assert "open in another program" in log


# A second program that takes the lock, says so, and keeps it until its input is closed.
OTHER_RUN = """
import sys
from pathlib import Path
from radar import db
lock = db.take_run_lock(Path("data/radar.db"))
print("ready" if lock else "no lock", flush=True)
sys.stdin.read()
"""


def test_two_runs_never_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[bool] = []
    replace_steps(monkeypatch, lambda: started.append(True))
    with subprocess.Popen(
        [sys.executable, "-c", OTHER_RUN], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "ready\n"
        code, log = run_scheduled()
        assert code == 1
        assert "another radar run is still working" in log
        assert started == []
        other.communicate()  # closes its input, so it ends by itself
    # The other program has ended, so the next run can start.
    assert run_scheduled()[0] == 0
    assert started == [True] * 4


def test_lock_is_free_after_a_run_with_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise OSError("disk is full")

    replace_steps(monkeypatch, fail)
    assert run_scheduled()[0] == 1
    replace_steps(monkeypatch, lambda: None)
    assert run_scheduled()[0] == 0


# The next tests only read the text of the Windows scripts. They do not start them, so whether
# Windows accepts the task is not tested here.
def test_scripts_have_no_keys_and_no_personal_paths() -> None:
    scripts = sorted(SCRIPTS.glob("*.ps1"))
    assert [script.name for script in scripts] == ["install-schedule.ps1", "remove-schedule.ps1"]
    for script in scripts:
        # Windows PowerShell cannot read other letters without a special mark in the file.
        text = script.read_text(encoding="ascii")
        for forbidden in ("RADAR_", "sk-ant", ":\\", "Users", "Password"):
            assert forbidden not in text


def test_install_script_asks_for_the_right_task() -> None:
    text = (SCRIPTS / "install-schedule.ps1").read_text(encoding="ascii")
    for expected in (
        "$times = '09:00', '14:00', '19:00'",
        "New-ScheduledTaskTrigger -Daily",
        "-StartWhenAvailable",  # a run that was missed starts later
        "-MultipleInstances IgnoreNew",
        "-LogonType Interactive",  # no stored password
        "-RunLevel Limited",  # no administrator rights
    ):
        assert expected in text


def test_both_scripts_use_the_same_task_and_can_show_a_plan() -> None:
    for script in SCRIPTS.glob("*.ps1"):
        text = script.read_text(encoding="ascii")
        assert "$taskName = 'Geo News Radar'" in text
        assert "SupportsShouldProcess" in text  # this gives the script its -WhatIf
        assert "$PSCmdlet.ShouldProcess($taskName" in text
