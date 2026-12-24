"""The "radar" command and everything that it can do."""

import logging
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from io import TextIOWrapper
from itertools import batched
from pathlib import Path
from typing import Annotated, get_args

import anthropic
import typer

from radar import db, dedupe, evaluate, icons, notify
from radar.analyze import BATCH_SIZE, analyze_batch, new_client
from radar.budget import BudgetError, get_cost
from radar.config import ConfigError, Settings, load_settings, load_sources, require_secret
from radar.fetch import FetchError, download, parse_feed
from radar.label import Sample, load_sample, make_sample, save_json
from radar.logsafe import hide_secrets, setup_logging
from radar.models import AnalyzedItem, Source, Topic
from radar.report import Numbers, build_report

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
                typer.echo(f"{source.name}: skipped, the last requests were too recent")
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
    result = download(
        source,
        etag,
        last_modified,
        may_redirect=lambda: db.take_request(connection, source.url, now),
    )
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
        waiting = db.count_new_items(connection)
        typer.echo(f"{done} analysed, {failed} failed, {waiting} still waiting")
        typer.echo(f"Cost: ${spent - before:.4f}. Spent today: ${spent:.4f} of ${limit:.2f}")
    if api_failed:
        raise typer.Exit(1)


@dataclass
class LeftOut:
    """How many items are in the database but not in the digest or the report."""

    ads: int
    unsure: int
    off_topic: int  # the topic is not in RADAR_TOPICS


def load_news(
    connection: sqlite3.Connection, topics: list[Topic], now: datetime
) -> tuple[dict[int, AnalyzedItem], LeftOut]:
    """Return the news to show, and how many items were left out. Each one is counted once."""
    # A fresh item can repeat a story from up to 48 hours before it, so we load twice that.
    analyzed = db.get_analyzed_items(connection, now - 2 * dedupe.WINDOW)
    news = {key: item for key, item in analyzed.items() if not item.is_ad}
    sure = {key: item for key, item in news.items() if item.confidence >= MIN_CONFIDENCE}
    items = {key: item for key, item in sure.items() if item.topic in topics}

    fresh = [item for item in analyzed.values() if item.published_at >= now - dedupe.WINDOW]
    ads = sum(item.is_ad for item in fresh)
    unsure = sum(not item.is_ad and item.confidence < MIN_CONFIDENCE for item in fresh)
    off_topic = sum(
        not item.is_ad and item.confidence >= MIN_CONFIDENCE and item.topic not in topics
        for item in fresh
    )
    return items, LeftOut(ads=ads, unsure=unsure, off_topic=off_topic)


def show_topic_filter(topics: list[Topic], off_topic: int) -> None:
    """Say how many items the filter left out. Without a filter, say nothing."""
    if set(topics) != set(get_args(Topic)):
        typer.echo(f"Topic filter left out {off_topic} items from the last 48 hours")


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
        items, left_out = load_news(connection, settings.topics, now)
        if left_out.unsure:
            typer.echo(f"Left out {left_out.unsure} items that Claude was not sure of")
        show_topic_filter(settings.topics, left_out.off_topic)
        ads_line = f"Left out {left_out.ads} ads from the last 48 hours"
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
        messages = notify.build_messages(items, stories, left_out.ads, left_out.off_topic, now)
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


@app.command()
def report(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan. No requests, and nothing is saved."),
    ] = False,
) -> None:
    """Create the local HTML report about the last 48 hours."""
    settings = load_settings()
    sources = load_sources(settings.sources_file)
    path = settings.report_file
    now = datetime.now(UTC)

    with closing(db.open_database(settings.database_file, read_only=dry_run)) as connection:
        for source in sources:
            if not icons.needs_icon(connection, source, now):
                continue
            if dry_run:
                typer.echo(f"{source.name}: would request the icon")
            elif icons.update_icon(connection, source, now):
                typer.echo(f"{source.name}: icon saved")
            else:
                typer.echo(f"{source.name}: no icon that we accept")

        items, left_out = load_news(connection, settings.topics, now)
        show_topic_filter(settings.topics, left_out.off_topic)
        answers = db.get_pair_answers(connection)
        # The report shows all fresh stories, also those that were already sent to Telegram.
        stories = dedupe.find_new_stories(items, set(), answers, now)
        if dry_run:
            typer.echo(f"Would write {len(stories)} stories to {path}")
            return
        page = build_report(
            [[items[item_id] for item_id in story] for story in stories],
            {source.name: db.get_icon(connection, source.url)[0] for source in sources},
            Numbers(
                ads=left_out.ads,
                unsure=left_out.unsure,
                off_topic=left_out.off_topic,
                cost=db.get_spent_today(connection, now),
                tokens=db.get_tokens_today(connection, now),
            ),
            now,
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n": other line endings would change the fingerprints in the security policy.
    path.write_text(page, encoding="utf-8", newline="\n")
    typer.echo(f"Saved {len(stories)} stories to {path}")


@app.command()
def run(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan of every step. Nothing is paid for or sent."),
    ] = False,
) -> None:
    """Run collect, analyze, digest and report, one after another. This costs money."""
    settings = load_settings()
    if not dry_run:
        # All keys are checked first, so that we do not pay Claude for a digest we cannot send.
        require_secret(settings.anthropic_api_key, "RADAR_ANTHROPIC_API_KEY")
        require_secret(settings.telegram_bot_token, "RADAR_TELEGRAM_BOT_TOKEN")
        require_secret(settings.telegram_chat_id, "RADAR_TELEGRAM_CHAT_ID")
        lock = db.take_run_lock(settings.database_file)
        if lock is None:
            typer.echo("Error: another radar run is still working. Nothing was done.", err=True)
            raise typer.Exit(1)
        with closing(lock):
            run_steps(dry_run=False)
    else:
        run_steps(dry_run=True)


def run_steps(dry_run: bool) -> None:
    """Start the four steps in order. A step that fails does not stop the others."""
    steps = {"collect": collect, "analyze": analyze, "digest": digest, "report": report}
    failed = []
    for name, step in steps.items():
        typer.echo(f"\n== {name} ==")
        try:
            step(dry_run=dry_run)
        except typer.Exit as stop:
            # The step has already said what went wrong. The next steps can still use the news
            # that is in the database.
            if stop.exit_code != 0:
                failed.append(name)
        except ConfigError as error:
            typer.echo(f"Error: {hide_secrets(str(error), [])}", err=True)
            failed.append(name)
        except Exception:
            logging.exception("%s: unexpected error", name)
            failed.append(name)
    if failed:
        typer.echo(f"\nFailed: {', '.join(failed)}", err=True)
        raise typer.Exit(1)


@app.command()
def label(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show how many items are labelled. Nothing is saved."),
    ] = False,
) -> None:
    """Choose the topic of 50 news items by hand. You can stop and continue later."""
    settings = load_settings()
    path = settings.sample_file
    if path.exists():
        sample = load_sample(path)
    else:
        with closing(db.open_database(settings.database_file, read_only=True)) as connection:
            sample = make_sample(connection)
        if dry_run:
            typer.echo(f"Would save {len(sample.items)} random items to {path}")
            return
        save_json(path, sample)

    done = sum(item.topic is not None for item in sample.items)
    typer.echo(f"{done} of {len(sample.items)} items are labelled")
    if not dry_run:
        ask_for_topics(sample, path)


def ask_for_topics(sample: Sample, path: Path) -> None:
    """Show the items without a topic one by one, and save the file after every answer."""
    topics = get_args(Topic)
    position = 0
    while position < len(sample.items):
        item = sample.items[position]
        if item.topic is not None:
            position += 1
            continue
        typer.echo(f"\n[{position + 1}/{len(sample.items)}] {item.source}\n{item.title}\n")
        for number, topic in enumerate(topics, start=1):
            typer.echo(f"  {number}  {topic}")
        answer = typer.prompt("Number (b = back, q = stop)").strip().lower()
        if answer == "q":
            typer.echo("Saved. Run the same command to continue.")
            return
        if answer == "b":
            position = max(position - 1, 0)
            sample.items[position].topic = None  # this item is asked again
        elif answer in [str(number) for number in range(1, len(topics) + 1)]:
            item.topic = topics[int(answer) - 1]
        else:
            typer.echo(f"Please type a number from 1 to {len(topics)}, b or q")
            continue
        save_json(path, sample)
    typer.echo("All items are labelled. Thank you!")


@app.command("eval")
def evaluate_topics(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan. No calls to Claude, and nothing is saved."),
    ] = False,
) -> None:
    """Measure how often Claude agrees with your labels. This costs money."""
    settings = load_settings()
    model = settings.claude_model
    limit = settings.daily_budget_usd
    get_cost(model, 0, 0)  # stops here if we do not know the price of the model
    if not settings.sample_file.exists():
        raise ConfigError("There is no sample yet. Run radar label first.")
    sample = load_sample(settings.sample_file)
    unlabelled = sum(item.topic is None for item in sample.items)
    predictions = evaluate.load_predictions(settings.predictions_file, model)
    missing = len(evaluate.get_missing(sample, predictions))

    if dry_run:
        typer.echo(f"{unlabelled} of {len(sample.items)} items still need your label")
        typer.echo(f"Would send {missing} items to {model}, {BATCH_SIZE} in one call")
        return
    # Claude is asked only at the end, so its topics cannot influence the person.
    if unlabelled:
        raise ConfigError(f"{unlabelled} items have no label yet. Run radar label first.")

    if missing:
        client = new_client(require_secret(settings.anthropic_api_key, "RADAR_ANTHROPIC_API_KEY"))
        with closing(db.open_database(settings.database_file)) as connection:
            before = db.get_spent_today(connection, datetime.now(UTC))
            problem = ""
            try:
                evaluate.ask_for_predictions(
                    client, connection, sample, predictions, settings.predictions_file, limit
                )
            except BudgetError as error:
                problem = str(error)
            except anthropic.APIError as error:
                # Through the log, because it hides secrets.
                logging.error("Claude API: %s: %s", type(error).__name__, error)
                problem = "Claude did not answer"
            spent = db.get_spent_today(connection, datetime.now(UTC))
        typer.echo(f"Cost: ${spent - before:.4f}. Spent today: ${spent:.4f} of ${limit:.2f}")
        if problem:
            # A result from a part of the sample could mislead, so none is shown.
            missing = len(evaluate.get_missing(sample, predictions))
            typer.echo(
                f"{problem}. {missing} items are left. Run the command again later.", err=True
            )
            raise typer.Exit(1)
    typer.echo(evaluate.describe_result(sample, predictions))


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
        # A key in the wrong line of .env could be part of the message.
        typer.echo(f"Error: {hide_secrets(str(error), [])}", err=True)
        sys.exit(1)
    except Exception:
        logging.exception("Unexpected error")
        sys.exit(1)
