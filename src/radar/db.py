"""SQLite storage. Values always go into SQL through "?", never by joining strings."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from radar.models import Analysis, NewsItem

KEEP_DAYS = 30
# One request in 15 minutes is at most 4 requests per hour.
REQUEST_INTERVAL = timedelta(minutes=15)

TABLES = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL UNIQUE,
    published_at TEXT NOT NULL,
    description TEXT NOT NULL,
    collected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feeds (
    url TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL,
    etag TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT ''
);
-- An item without a row here is not analysed yet. A failed item has only a status.
CREATE TABLE IF NOT EXISTS analyses (
    item_id INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('done', 'failed')),
    summary_ka TEXT,
    topic TEXT,
    organizations TEXT,
    places TEXT,
    confidence REAL,
    analyzed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY,
    called_at TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL
);
"""


def to_text(moment: datetime) -> str:
    """Store every time in UTC and in one format, so that texts sort like times."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def open_database(path: Path, read_only: bool = False) -> sqlite3.Connection:
    """Open the database. In read-only mode, nothing on the disk can change."""
    if read_only:
        # Work on a copy in memory. An older file may not have all the tables yet,
        # and we can add them to the copy.
        connection = sqlite3.connect(":memory:")
        if path.exists():
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as file:
                file.backup(connection)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
    connection.executescript(TABLES)
    # SQLite follows ON DELETE CASCADE only if we ask: a deleted item takes its analysis along.
    connection.execute("PRAGMA foreign_keys = ON")
    if read_only:
        connection.execute("PRAGMA query_only = ON")  # a write is now an error
    return connection


def may_request(connection: sqlite3.Connection, url: str, now: datetime) -> bool:
    """Say if enough time has passed since the last request to this feed."""
    row = connection.execute("SELECT requested_at FROM feeds WHERE url = ?", (url,)).fetchone()
    return row is None or datetime.fromisoformat(row[0]) <= now - REQUEST_INTERVAL


def save_request_time(connection: sqlite3.Connection, url: str, now: datetime) -> None:
    with connection:  # saves the change at the end, or cancels it after an error
        connection.execute(
            "INSERT INTO feeds (url, requested_at) VALUES (?, ?) "
            "ON CONFLICT (url) DO UPDATE SET requested_at = excluded.requested_at",
            (url, to_text(now)),
        )


def get_feed_headers(connection: sqlite3.Connection, url: str) -> tuple[str, str]:
    """Return the ETag and Last-Modified values from the last download."""
    row = connection.execute(
        "SELECT etag, last_modified FROM feeds WHERE url = ?", (url,)
    ).fetchone()
    return (row[0], row[1]) if row else ("", "")


def save_items(
    connection: sqlite3.Connection,
    url: str,
    items: list[NewsItem],
    etag: str,
    last_modified: str,
    now: datetime,
) -> int:
    """Store the new items of one feed and return how many there were."""
    oldest = now - timedelta(days=KEEP_DAYS)
    added = 0
    # The items and the ETag are saved together. If the items fail, the ETag is not saved,
    # so the next run downloads the feed again.
    with connection:
        for item in items:
            if item.published_at < oldest:
                continue
            cursor = connection.execute(
                "INSERT INTO items "
                "(source, title, link, published_at, description, collected_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (link) DO NOTHING",
                (
                    item.source,
                    item.title,
                    item.link,
                    to_text(item.published_at),
                    item.description,
                    to_text(now),
                ),
            )
            added += cursor.rowcount  # 1 for a new item, 0 if the link is already stored
        connection.execute(
            "UPDATE feeds SET etag = ?, last_modified = ? WHERE url = ?",
            (etag, last_modified, url),
        )
    return added


def count_old_items(connection: sqlite3.Connection, now: datetime) -> int:
    oldest = to_text(now - timedelta(days=KEEP_DAYS))
    row = connection.execute(
        "SELECT COUNT(*) FROM items WHERE published_at < ?", (oldest,)
    ).fetchone()
    return int(row[0])


def delete_old_items(connection: sqlite3.Connection, now: datetime) -> int:
    oldest = to_text(now - timedelta(days=KEEP_DAYS))
    with connection:
        return connection.execute("DELETE FROM items WHERE published_at < ?", (oldest,)).rowcount


def get_new_items(connection: sqlite3.Connection, limit: int) -> dict[int, NewsItem]:
    """Return items that are not analysed yet, newest first. The keys are the item IDs."""
    rows = connection.execute(
        "SELECT id, source, title, link, published_at, description FROM items "
        "WHERE id NOT IN (SELECT item_id FROM analyses) "
        "ORDER BY published_at DESC, id DESC LIMIT ?",
        (limit,),
    )
    return {
        row[0]: NewsItem(
            source=row[1],
            title=row[2],
            link=row[3],
            published_at=datetime.fromisoformat(row[4]),
            description=row[5],
        )
        for row in rows
    }


def save_analysis(connection: sqlite3.Connection, analysis: Analysis, now: datetime) -> None:
    with connection:
        connection.execute(
            "INSERT INTO analyses (item_id, status, summary_ka, topic, organizations, places, "
            "confidence, analyzed_at) VALUES (?, 'done', ?, ?, ?, ?, ?, ?)",
            (
                analysis.item_id,
                analysis.summary_ka,
                analysis.topic,
                # SQLite has no lists, so they are stored as JSON text.
                json.dumps(analysis.organizations, ensure_ascii=False),
                json.dumps(analysis.places, ensure_ascii=False),
                analysis.confidence,
                to_text(now),
            ),
        )


def save_failure(connection: sqlite3.Connection, item_id: int, now: datetime) -> None:
    """Mark an item as failed. The wrong answer itself is not stored."""
    with connection:
        connection.execute(
            "INSERT INTO analyses (item_id, status, analyzed_at) VALUES (?, 'failed', ?)",
            (item_id, to_text(now)),
        )


def save_call(connection: sqlite3.Connection, model: str, cost: float, now: datetime) -> int:
    """Store a call to Claude and return its ID."""
    with connection:
        cursor = connection.execute(
            "INSERT INTO api_calls (called_at, model, cost_usd) VALUES (?, ?, ?)",
            (to_text(now), model, cost),
        )
    return int(cursor.lastrowid or 0)


def save_real_cost(
    connection: sqlite3.Connection,
    call_id: int,
    input_tokens: int,
    output_tokens: int,
    cost: float,
) -> None:
    with connection:
        connection.execute(
            "UPDATE api_calls SET input_tokens = ?, output_tokens = ?, cost_usd = ? WHERE id = ?",
            (input_tokens, output_tokens, cost, call_id),
        )


def get_spent_today(connection: sqlite3.Connection, now: datetime) -> float:
    """Return the cost of all calls since midnight, in UTC."""
    midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    row = connection.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM api_calls WHERE called_at >= ?",
        (to_text(midnight),),
    ).fetchone()
    return float(row[0])
