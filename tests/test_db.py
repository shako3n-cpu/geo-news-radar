import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from radar import db
from radar.models import NewsItem

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
FEED = "https://news.example/feed"
FILE = Path("data/radar.db")


def make_item(number: int, published_at: datetime = NOW, title: str = "ამბავი") -> NewsItem:
    return NewsItem(
        source="Test",
        title=title,
        link=f"https://news.example/{number}",
        published_at=published_at,
        description="აღწერა",
    )


def save(connection: sqlite3.Connection, items: list[NewsItem]) -> int:
    return db.save_items(connection, FEED, items, '"1"', "yesterday", NOW)


def test_same_item_is_stored_once() -> None:
    connection = db.open_database(FILE)
    assert save(connection, [make_item(1), make_item(2)]) == 2
    assert save(connection, [make_item(2), make_item(3)]) == 1
    assert connection.execute("SELECT COUNT(*) FROM items").fetchone() == (3,)


def test_sql_in_a_title_is_only_text() -> None:
    connection = db.open_database(FILE)
    title = "x'); DROP TABLE items; --"
    save(connection, [make_item(1, title=title)])
    assert connection.execute("SELECT title FROM items").fetchone() == (title,)


def test_items_older_than_30_days_are_deleted_and_not_stored_again() -> None:
    connection = db.open_database(FILE)
    item = make_item(1, NOW - timedelta(days=29))
    assert save(connection, [item, make_item(2, NOW - timedelta(days=31))]) == 1

    later = NOW + timedelta(days=2)
    assert db.count_old_items(connection, later) == 1
    assert db.delete_old_items(connection, later) == 1
    assert db.save_items(connection, FEED, [item], "", "", later) == 0


def test_at_most_four_requests_per_hour() -> None:
    connection = db.open_database(FILE)
    allowed = 0
    for minute in range(60):
        moment = NOW + timedelta(minutes=minute)
        if db.may_request(connection, FEED, moment):
            db.save_request_time(connection, FEED, moment)
            allowed += 1
    assert allowed == 4


def test_feed_headers_are_remembered() -> None:
    connection = db.open_database(FILE)
    assert db.get_feed_headers(connection, FEED) == ("", "")
    db.save_request_time(connection, FEED, NOW)
    save(connection, [])
    db.save_request_time(connection, FEED, NOW + timedelta(hours=1))
    assert db.get_feed_headers(connection, FEED) == ('"1"', "yesterday")


def test_etag_is_not_saved_if_items_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = db.open_database(FILE)
    db.save_request_time(connection, FEED, NOW)
    connection.execute("DROP TABLE items")
    with pytest.raises(sqlite3.OperationalError):
        save(connection, [make_item(1)])
    assert db.get_feed_headers(connection, FEED) == ("", "")


def test_read_only_mode_changes_nothing() -> None:
    db.open_database(FILE, read_only=True).close()
    assert not FILE.exists()

    db.open_database(FILE).close()
    connection = db.open_database(FILE, read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        save(connection, [make_item(1)])


def test_read_only_mode_can_open_an_older_file() -> None:
    connection = db.open_database(FILE)
    save(connection, [make_item(1)])
    connection.execute("DROP TABLE analyses")
    connection.close()
    before = FILE.read_bytes()
    assert list(db.get_new_items(db.open_database(FILE, read_only=True), 10)) == [1]
    assert FILE.read_bytes() == before


def test_newest_items_come_first() -> None:
    connection = db.open_database(FILE)
    save(connection, [make_item(1, NOW - timedelta(days=1)), make_item(2), make_item(3)])
    assert list(db.get_new_items(connection, 2)) == [3, 2]


def test_deleted_item_takes_its_analysis_along() -> None:
    connection = db.open_database(FILE)
    save(connection, [make_item(1)])
    db.save_failure(connection, 1, NOW)
    db.delete_old_items(connection, NOW + timedelta(days=31))
    assert connection.execute("SELECT COUNT(*) FROM analyses").fetchone() == (0,)


def test_one_site_cannot_take_all_the_places() -> None:
    connection = db.open_database(FILE)
    save(connection, [make_item(number) for number in range(1, 31)])  # 30 new items from "Test"
    older = [make_item(number, NOW - timedelta(hours=number)) for number in (41, 42)]
    save(connection, [item.model_copy(update={"source": "Other"}) for item in older])
    chosen = [item.source for item in db.get_new_items(connection, 5).values()]
    assert chosen == ["Test", "Other", "Test", "Other", "Test"]
    assert db.count_new_items(connection) == 32
