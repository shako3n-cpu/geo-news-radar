"""The "radar" command. Each stage of the project adds its own commands here."""

import logging
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from io import TextIOWrapper
from itertools import batched
from typing import Annotated

import anthropic
import typer

from radar import db, dedupe, notify
from radar.analyze import BATCH_SIZE, analyze_batch, new_client
from radar.budget import BudgetError, get_cost
from radar.config import ConfigError, Settings, load_settings, load_sources, require_secret
from radar.fetch import FetchError, download, parse_feed
from radar.logsafe import setup_logging
from radar.models import AnalyzedItem, Source

# News that Claude is less sure about is not sent. Text that gives orders also gets a low value.
MIN_CONFIDENCE = 0.5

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


@app.command()
def digest(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the digest. Nothing is sent, paid for or saved."),
    ] = False,
) -> None:
    """Merge duplicate stories and send the new ones to Telegram."""
    settings = load_settings()
    now = datetime.now(UTC)

    with closing(db.open_database(settings.database_file, read_only=dry_run)) as connection:
        # A fresh item can repeat a story from up to 48 hours before it, so we load twice that.
        analyzed = db.get_analyzed_items(connection, now - 2 * dedupe.WINDOW)
        news = {key: item for key, item in analyzed.items() if not item.is_ad}
        items = {key: item for key, item in news.items() if item.confidence >= MIN_CONFIDENCE}
        if len(items) < len(news):
            typer.echo(f"{len(news) - len(items)} items left out, Claude was not sure of them")
        ads = sum(
            item.is_ad and item.published_at >= now - dedupe.WINDOW for item in analyzed.values()
        )
        ads_line = f"Left out {ads} ads from the last 48 hours"
        sent = db.get_sent_ids(connection)
        unsure = dedupe.find_unsure_pairs(items, sent, db.get_pair_answers(connection))

        if dry_run:
            typer.echo(f"Would ask Claude about {len(unsure)} possible duplicates")
        else:
            # Both are checked first, so that we do not pay Claude for a digest we cannot send.
            token = require_secret(settings.telegram_bot_token, "RADAR_TELEGRAM_BOT_TOKEN")
            chat_id = require_secret(settings.telegram_chat_id, "RADAR_TELEGRAM_CHAT_ID")
            if unsure:
                ask_about_duplicates(connection, settings, items, unsure)

        answers = db.get_pair_answers(connection)
        stories = dedupe.find_new_stories(items, sent, answers, now)
        messages = notify.build_messages(items, stories, now)
        merged = sum(len(story) - 1 for story in stories)
        plan = f"{len(stories)} stories in {len(messages)} messages, {merged} duplicates merged"
        if dry_run:
            for message in messages:
                typer.echo(f"{notify.to_plain(message.text)}\n")
            typer.echo(f"Would send {plan}")
            typer.echo(ads_line)
            return
        if not messages:
            typer.echo("No new stories to send")
            typer.echo(ads_line)
            return
        send_messages(connection, token, chat_id, messages)
        typer.echo(f"Sent {plan}")
        typer.echo(ads_line)


def ask_about_duplicates(
    connection: sqlite3.Connection,
    settings: Settings,
    items: dict[int, AnalyzedItem],
    unsure: list[dedupe.Pair],
) -> None:
    """Let Claude decide the unsure pairs. After an error, the digest is still sent."""
    model = settings.claude_model
    get_cost(model, 0, 0)  # stops here if we do not know the price of the model
    client = new_client(require_secret(settings.anthropic_api_key, "RADAR_ANTHROPIC_API_KEY"))
    before = db.get_spent_today(connection, datetime.now(UTC))
    try:
        dedupe.decide_pairs(client, connection, items, unsure, model, settings.daily_budget_usd)
    except BudgetError as error:
        typer.echo(f"{error}. The digest may repeat a story.", err=True)
    except anthropic.APIError as error:
        logging.error("Claude API: %s: %s", type(error).__name__, error)
        typer.echo("Claude did not answer. The digest may repeat a story.", err=True)
    spent = db.get_spent_today(connection, datetime.now(UTC))
    typer.echo(f"Asked about {len(unsure)} possible duplicates. Cost: ${spent - before:.4f}")


def send_messages(
    connection: sqlite3.Connection, token: str, chat_id: str, messages: list[notify.Message]
) -> None:
    """Send the messages one by one, and stop at the first problem."""
    for number, message in enumerate(messages):
        if number > 0:
            time.sleep(notify.PAUSE_SECONDS)
        # Marked before sending: if the program stops in the middle, nothing is sent twice.
        db.save_sent(connection, message.item_ids, datetime.now(UTC))
        try:
            notify.send_message(token, chat_id, message.text)
        except notify.NotSentError as error:
            db.delete_sent(connection, message.item_ids)
            # Through the log, because it hides secrets.
            logging.error("Telegram: %s. %d messages were sent before.", error, number)
            raise typer.Exit(1) from None
        except notify.UnknownDeliveryError as error:
            logging.error(
                "Telegram: %s. Check the chat: message %d may be missing. "
                "It will not be sent again.",
                error,
                number + 1,
            )
            raise typer.Exit(1) from None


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
