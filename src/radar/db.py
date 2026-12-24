"""SQLite storage. Values always go into SQL through "?", never by joining strings."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from radar.models import Analysis, AnalyzedItem, NewsItem

KEEP_DAYS = 30
# One request in 15 minutes is at most 4 requests per hour.
REQUEST_INTERVAL = timedelta(minutes=15)
# Icons are requested from the same sites, so feeds and icons together have this limit.
MAX_REQUESTS_PER_HOUR = 4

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
-- Every request of the last hour, for feeds and for icons. "url" is the feed of the source.
CREATE TABLE IF NOT EXISTS requests (
    url TEXT NOT NULL,
    requested_at TEXT NOT NULL
);
-- The icon of each source. The image is empty if the site has none that we accept.
CREATE TABLE IF NOT EXISTS icons (
    url TEXT PRIMARY KEY,
    tried_at TEXT NOT NULL,
    image BLOB NOT NULL DEFAULT x''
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
    analyzed_at TEXT NOT NULL,
    is_ad INTEGER
);
CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY,
    called_at TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL
);
-- Claude's answers about possible duplicates. The first item is the older one.
CREATE TABLE IF NOT EXISTS pairs (
    first_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    second_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    same_story INTEGER NOT NULL,
    decided_at TEXT NOT NULL,
    PRIMARY KEY (first_id, second_id)
);
-- Items that were in a digest, also those that were merged into another item.
CREATE TABLE IF NOT EXISTS sent_items (
    item_id INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    sent_at TEXT NOT NULL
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
    # A database from before the "is_ad" column gets it here. The old analyses have no value
    # in it, and get_new_items() returns them to be analysed again.
    columns = [row[1] for row in connection.execute("PRAGMA table_info(analyses)")]
    if "is_ad" not in columns:
        connection.execute("ALTER TABLE analyses ADD COLUMN is_ad INTEGER")
    # SQLite follows ON DELETE CASCADE only if we ask: a deleted item takes its analysis along.
    connection.execute("PRAGMA foreign_keys = ON")
    if read_only:
        connection.execute("PRAGMA query_only = ON")  # a write is now an error
    return connection


def take_run_lock(database_file: Path) -> sqlite3.Connection | None:
    """Return a lock that only one program can hold, or None if another run has it now.

    A second small SQLite file is the lock. The operating system frees it when the program
    ends, also after a crash, so an old lock can never block the next run.
    """
    database_file.parent.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(database_file.with_suffix(".lock"), timeout=0)
    try:
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as error:
        lock.close()
        if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
            return None
        raise
    return lock


def may_request(connection: sqlite3.Connection, url: str, now: datetime) -> bool:
    """Say if enough time has passed since the last request to this feed."""
    row = connection.execute("SELECT requested_at FROM feeds WHERE url = ?", (url,)).fetchone()
    waited = row is None or datetime.fromisoformat(row[0]) <= now - REQUEST_INTERVAL
    return waited and is_under_hourly_limit(connection, url, now)


def is_under_hourly_limit(connection: sqlite3.Connection, url: str, now: datetime) -> bool:
    """Say if a source had fewer than 4 requests in the last hour. Icons count too."""
    row = connection.execute(
        "SELECT COUNT(*) FROM requests WHERE url = ? AND requested_at > ?",
        (url, to_text(now - timedelta(hours=1))),
    ).fetchone()
    return int(row[0]) < MAX_REQUESTS_PER_HOUR


def log_request(connection: sqlite3.Connection, url: str, now: datetime) -> None:
    """Remember a request for the hourly limit, and forget those that are too old to matter."""
    connection.execute(
        "INSERT INTO requests (url, requested_at) VALUES (?, ?)", (url, to_text(now))
    )
    connection.execute(
        "DELETE FROM requests WHERE requested_at <= ?", (to_text(now - timedelta(hours=1)),)
    )


def take_request(connection: sqlite3.Connection, url: str, now: datetime) -> bool:
    """Count one more request, such as a redirect. Return False if the hourly limit is reached."""
    if not is_under_hourly_limit(connection, url, now):
        return False
    with connection:
        log_request(connection, url, now)
    return True


def save_request_time(connection: sqlite3.Connection, url: str, now: datetime) -> None:
    with connection:  # saves the change at the end, or cancels it after an error
        connection.execute(
            "INSERT INTO feeds (url, requested_at) VALUES (?, ?) "
            "ON CONFLICT (url) DO UPDATE SET requested_at = excluded.requested_at",
            (url, to_text(now)),
        )
        log_request(connection, url, now)


def get_icon(connection: sqlite3.Connection, url: str) -> tuple[bytes, datetime | None]:
    """Return the stored icon of a source (b"" if there is none) and when we last asked for it."""
    row = connection.execute("SELECT image, tried_at FROM icons WHERE url = ?", (url,)).fetchone()
    return (row[0], datetime.fromisoformat(row[1])) if row else (b"", None)


def save_icon_try(connection: sqlite3.Connection, url: str, now: datetime) -> None:
    """Store the time before an icon is requested, so that failed requests count too."""
    with connection:
        connection.execute(
            "INSERT INTO icons (url, tried_at) VALUES (?, ?) "
            "ON CONFLICT (url) DO UPDATE SET tried_at = excluded.tried_at",
            (url, to_text(now)),
        )
        log_request(connection, url, now)


def save_icon(connection: sqlite3.Connection, url: str, image: bytes) -> None:
    with connection:
        connection.execute("UPDATE icons SET image = ? WHERE url = ?", (image, url))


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
    """Return items that are not analysed yet. The keys are the item IDs.

    First comes the newest item of every source, then the second newest of every source, and so
    on. So one site with many items cannot take the places of all the others.
    """
    rows = connection.execute(
        "SELECT id, source, title, link, published_at, description FROM ("
        "SELECT *, ROW_NUMBER() OVER "
        "(PARTITION BY source ORDER BY published_at DESC, id DESC) AS place "
        "FROM items WHERE id NOT IN "
        "(SELECT item_id FROM analyses WHERE status = 'failed' OR is_ad IS NOT NULL)) "
        "ORDER BY place, published_at DESC, id DESC LIMIT ?",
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


def count_new_items(connection: sqlite3.Connection) -> int:
    """Return how many items are not analysed yet."""
    return len(get_new_items(connection, limit=-1))  # in SQLite, -1 means "no limit"


def get_random_new_items(connection: sqlite3.Connection, limit: int) -> list[NewsItem]:
    """Return random items that Claude has never seen."""
    rows = connection.execute(
        "SELECT source, title, link, published_at, description FROM items "
        "WHERE id NOT IN (SELECT item_id FROM analyses) ORDER BY RANDOM() LIMIT ?",
        (limit,),
    )
    return [
        NewsItem(
            source=row[0],
            title=row[1],
            link=row[2],
            published_at=datetime.fromisoformat(row[3]),
            description=row[4],
        )
        for row in rows
    ]


def save_analysis(connection: sqlite3.Connection, analysis: Analysis, now: datetime) -> None:
    with connection:
        # REPLACE, because an item from an older version can be analysed again.
        connection.execute(
            "REPLACE INTO analyses (item_id, status, summary_ka, topic, organizations, places, "
            "confidence, is_ad, analyzed_at) VALUES (?, 'done', ?, ?, ?, ?, ?, ?, ?)",
            (
                analysis.item_id,
                analysis.summary_ka,
                analysis.topic,
                # SQLite has no lists, so they are stored as JSON text.
                json.dumps(analysis.organizations, ensure_ascii=False),
                json.dumps(analysis.places, ensure_ascii=False),
                analysis.confidence,
                analysis.is_ad,
                to_text(now),
            ),
        )


def save_failure(connection: sqlite3.Connection, item_id: int, now: datetime) -> None:
    """Mark an item as failed. The wrong answer itself is not stored."""
    with connection:
        connection.execute(
            "REPLACE INTO analyses (item_id, status, analyzed_at) VALUES (?, 'failed', ?)",
            (item_id, to_text(now)),
        )


def get_analyzed_items(connection: sqlite3.Connection, since: datetime) -> dict[int, AnalyzedItem]:
    """Return the analysed items published after a moment, oldest first."""
    rows = connection.execute(
        "SELECT id, source, title, link, published_at, description, summary_ka, topic, is_ad, "
        "confidence FROM items JOIN analyses ON item_id = id "
        "WHERE status = 'done' AND is_ad IS NOT NULL AND published_at >= ? "
        "ORDER BY published_at, id",
        (to_text(since),),
    )
    return {
        row[0]: AnalyzedItem(
            source=row[1],
            title=row[2],
            link=row[3],
            published_at=datetime.fromisoformat(row[4]),
            description=row[5],
            summary_ka=row[6],
            topic=row[7],
            is_ad=row[8],
            confidence=row[9],
        )
        for row in rows
    }


def save_pair_answers(
    connection: sqlite3.Connection, answers: dict[tuple[int, int], bool], now: datetime
) -> None:
    with connection:
        connection.executemany(
            "INSERT INTO pairs (first_id, second_id, same_story, decided_at) VALUES (?, ?, ?, ?)",
            [(first, second, same, to_text(now)) for (first, second), same in answers.items()],
        )


def get_pair_answers(connection: sqlite3.Connection) -> dict[tuple[int, int], bool]:
    rows = connection.execute("SELECT first_id, second_id, same_story FROM pairs")
    return {(row[0], row[1]): bool(row[2]) for row in rows}


def save_sent(connection: sqlite3.Connection, item_ids: list[int], now: datetime) -> None:
    """Mark items as sent. An item that is already marked raises an IntegrityError."""
    with connection:
        connection.executemany(
            "INSERT INTO sent_items (item_id, sent_at) VALUES (?, ?)",
            [(item_id, to_text(now)) for item_id in item_ids],
        )


def delete_sent(connection: sqlite3.Connection, item_ids: list[int]) -> None:
    """Take the marks away, because Telegram did not accept the message."""
    with connection:
        connection.executemany(
            "DELETE FROM sent_items WHERE item_id = ?", [(item_id,) for item_id in item_ids]
        )


def get_sent_ids(connection: sqlite3.Connection) -> set[int]:
    return {row[0] for row in connection.execute("SELECT item_id FROM sent_items")}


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


def get_tokens_today(connection: sqlite3.Connection, now: datetime) -> int:
    """Return the tokens of all calls since midnight, in UTC: input and output together."""
    row = connection.execute(
        "SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM api_calls WHERE called_at >= ?",
        (to_text(get_midnight(now)),),
    ).fetchone()
    return int(row[0])


def get_midnight(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def get_spent_today(connection: sqlite3.Connection, now: datetime) -> float:
    """Return the cost of all calls since midnight, in UTC."""
    row = connection.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM api_calls WHERE called_at >= ?",
        (to_text(get_midnight(now)),),
    ).fetchone()
    return float(row[0])
