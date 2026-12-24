"""The "radar" command. Each stage of the project adds its own commands here."""

import logging
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from io import TextIOWrapper
from itertools import batched
from typing import Annotated

import anthropic
import typer

from radar import db
from radar.analyze import BATCH_SIZE, analyze_batch, new_client
from radar.budget import BudgetError, get_cost
from radar.config import ConfigError, load_settings, load_sources, require_secret
from radar.fetch import FetchError, download, parse_feed
from radar.logsafe import setup_logging
from radar.models import Source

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


@app.command()
def collect(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan. No requests, and nothing is saved."),
    ] = False,
) -> None:
    """Collect new items from the RSS feeds."""
    settings = load_settings()
    sources = load_sources(settings.sources_file)
    now = datetime.now(UTC)
    tried = 0
    failed = 0

    with closing(db.open_database(settings.database_file, read_only=dry_run)) as connection:
        for source in sources:
            if not db.may_request(connection, source.url, now):
                typer.echo(f"{source.name}: skipped, last request was under 15 minutes ago")
                continue
            if dry_run:
                typer.echo(f"{source.name}: would request {source.url}")
                continue
            tried += 1
            try:
                typer.echo(f"{source.name}: {collect_source(connection, source, now)}")
            except FetchError as error:
                failed += 1
                typer.echo(f"{source.name}: failed, {error}", err=True)
            except Exception:
                # One broken source must not stop the others.
                failed += 1
                logging.exception("%s: unexpected error", source.name)

        if dry_run:
            old = db.count_old_items(connection, now)
            typer.echo(f"Would delete {old} items older than {db.KEEP_DAYS} days")
        else:
            old = db.delete_old_items(connection, now)
            typer.echo(f"Deleted {old} items older than {db.KEEP_DAYS} days")

    if tried > 0 and failed == tried:
        typer.echo("Error: every source failed", err=True)
        raise typer.Exit(1)


def collect_source(connection: sqlite3.Connection, source: Source, now: datetime) -> str:
    """Download one feed, store its new items and describe the result."""
    # The time is saved before the request, so failed requests count for the limit too.
    db.save_request_time(connection, source.url, now)
    etag, last_modified = db.get_feed_headers(connection, source.url)
    result = download(source, etag, last_modified)
    if result.body is None:
        return "no changes since the last request"

    items, skipped = parse_feed(result.body, source, now)
    added = db.save_items(connection, source.url, items, result.etag, result.last_modified, now)
    return f"{added} new, {len(items) - added} already known or too old, {skipped} skipped"


@app.command()
def analyze(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan. No calls to Claude, and nothing is saved."),
    ] = False,
) -> None:
    """Summarise and classify new items with Claude. This costs money."""
    settings = load_settings()
    model = settings.claude_model
    limit = settings.daily_budget_usd
    get_cost(model, 0, 0)  # stops here if we do not know the price of the model
    done = 0
    failed = 0

    with closing(db.open_database(settings.database_file, read_only=dry_run)) as connection:
        items = db.get_new_items(connection, settings.max_items_per_run)
        before = db.get_spent_today(connection, datetime.now(UTC))
        if dry_run:
            for item in items.values():
                typer.echo(f"{item.source}: {item.title}")
            typer.echo(f"Would send {len(items)} items to {model}, {BATCH_SIZE} in one call")
            typer.echo(f"Spent today: ${before:.4f} of ${limit:.2f}")
            return
        if not items:
            typer.echo("No new items to analyse")
            return

        client = new_client(require_secret(settings.anthropic_api_key, "RADAR_ANTHROPIC_API_KEY"))
        api_failed = False
        try:
            for batch in batched(items.items(), BATCH_SIZE):
                counts = analyze_batch(client, connection, dict(batch), model, limit)
                done += counts[0]
                failed += counts[1]
        except BudgetError as error:
            typer.echo(f"{error}. The other items wait for the next run.", err=True)
        except anthropic.APIError as error:
            # Through the log, because it hides secrets.
            logging.error("Claude API: %s: %s", type(error).__name__, error)
            api_failed = True

        spent = db.get_spent_today(connection, datetime.now(UTC))
        typer.echo(f"{done} analysed, {failed} failed, {len(items) - done - failed} not processed")
        typer.echo(f"Cost: ${spent - before:.4f}. Spent today: ${spent:.4f} of ${limit:.2f}")
    if api_failed:
        raise typer.Exit(1)


def main() -> None:
    """Start the program. Errors are shown without secrets."""
    # On Windows, output that goes to a file cannot hold Georgian letters by default.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    setup_logging()  # basic protection until the settings are loaded
    try:
        app()
    except ConfigError as error:
        typer.echo(f"Error: {error}", err=True)
        sys.exit(1)
    except Exception:
        logging.exception("Unexpected error")
        sys.exit(1)
