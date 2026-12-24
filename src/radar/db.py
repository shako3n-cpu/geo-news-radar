"""SQLite storage. Values always go into SQL through "?", never by joining strings."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from radar.models import NewsItem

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
"""


def to_text(moment: datetime) -> str:
    """Store every time in UTC and in one format, so that texts sort like times."""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def open_database(path: Path, read_only: bool = False) -> sqlite3.Connection:
    """Open the database. In read-only mode, nothing on the disk can change."""
    if read_only and path.exists():
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    if read_only:
        connection = sqlite3.connect(":memory:")  # an empty database, not on the disk
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
    connection.executescript(TABLES)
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
