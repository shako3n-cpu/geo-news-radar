"""The "radar-scheduled" command: "radar run" without a window, with its output in a log file.

Windows Task Scheduler or cron starts it. Nobody sees the screen then, so everything that
"radar run" prints goes to data/radar.log. Secrets are hidden, and the size has a limit.
"""

import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from typing import TextIO

from radar import cli
from radar.config import ConfigError, load_settings
from radar.logsafe import get_secrets, hide_secrets

# The folder "data" is not in git. The path is not in .env, because problems with .env
# must reach the log too.
LOG_FILE = Path("data/radar.log")
MAX_LOG_BYTES = 1_000_000
MAX_LINE = 2_000  # so that a few huge lines from a news site cannot fill the file


class SafeLog(io.TextIOBase):
    """Takes the place of the screen. Writes whole lines to a file, without secrets."""

    def __init__(self, file: TextIO, secrets: list[str]) -> None:
        self.file = file
        self.secrets = secrets
        self.unfinished = ""

    def write(self, text: str) -> int:
        # A key could arrive in two pieces, so a line is cleaned only when it is complete.
        *lines, self.unfinished = (self.unfinished + text).split("\n")
        for line in lines:
            self.write_line(line)
        return len(text)

    def write_line(self, line: str) -> None:
        line = hide_secrets(line, self.secrets)[:MAX_LINE] + "\n"
        if self.file.tell() + len(line.encode()) <= MAX_LOG_BYTES:
            self.file.write(line)
            self.file.flush()  # if the program is stopped, the log still has every line


def make_room(path: Path) -> None:
    """Start a new file when the log is half full. Only one older file is kept."""
    if path.exists() and path.stat().st_size > MAX_LOG_BYTES / 2:
        path.replace(path.with_suffix(".old.log"))


def main() -> None:
    """Do the same as "radar run", but write to the log file and not to the screen."""
    secrets: list[str] = []
    problem = ""
    try:
        secrets = get_secrets(load_settings())
    except ConfigError as error:
        problem = str(error)  # our own text: it names the setting, but not its value
    except Exception:
        # The details of this error could hold a part of .env, so they are not in the log.
        problem = "Cannot read .env. Save it as UTF-8 and close it in other programs."

    LOG_FILE.parent.mkdir(exist_ok=True)
    note = ""
    try:
        make_room(LOG_FILE)
    except PermissionError:  # Windows cannot rename a file that another program has open
        note = "The log is open in another program, so no new file was started.\n"
    with LOG_FILE.open("a", encoding="utf-8", newline="\n") as file:
        log = SafeLog(file, secrets)
        with redirect_stdout(log), redirect_stderr(log):
            print(f"\n=== Started {datetime.now():%Y-%m-%d %H:%M:%S} ===")
            print(note, end="")
            # Options such as --dry-run are passed on, so they never start a paid run.
            sys.argv = ["radar", "run", *sys.argv[1:]]
            code: object = 0
            try:
                if problem:
                    # Without the settings we do not know what to hide, so nothing may run.
                    print(f"Error: {problem} Nothing was started.")
                    sys.exit(1)
                cli.main()
            except SystemExit as stop:
                code = stop.code or 0
                raise  # Task Scheduler shows this code as the last result
            finally:
                print(f"\n=== Ended {datetime.now():%Y-%m-%d %H:%M:%S}, exit code {code} ===")
