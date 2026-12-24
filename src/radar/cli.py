"""The "radar" command. Each stage of the project adds its own commands here."""

import logging
import sys
from importlib.metadata import version
from typing import Annotated

import typer

from radar.config import ConfigError, load_settings
from radar.logsafe import setup_logging

# Typer's own error pages can show the values of variables, so they are turned off.
app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False)


def show_version(wanted: bool) -> None:
    if wanted:
        typer.echo(f"radar {version('geo-news-radar')}")
        raise typer.Exit()


@app.callback()
def prepare(
    show: Annotated[
        bool,
        typer.Option("--version", callback=show_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    """Collect Georgian news, summarise it with Claude and send a digest to Telegram."""
    # Typer runs this function before every command.
    setup_logging(load_settings())


def main() -> None:
    """Start the program. Errors are shown without secrets."""
    setup_logging()  # basic protection until the settings are loaded
    try:
        app()
    except ConfigError as error:
        typer.echo(f"Error: {error}", err=True)
        sys.exit(1)
    except Exception:
        logging.exception("Unexpected error")
        sys.exit(1)
