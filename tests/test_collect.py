"""Tests of the whole "radar collect" command, with a fake download."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from radar import cli, db, fetch
from radar.fetch import Download, FetchError
from radar.models import Source

FEED = """<rss version="2.0"><channel><item><title>ამბავი</title>
<link>https://{host}/1</link><description>აღწერა</description></item></channel></rss>"""


@pytest.fixture(autouse=True)
def two_sources() -> None:
    Path("sources.toml").write_text(
        '[[sources]]\nname = "One"\nurl = "https://one.example/feed"\ndomains = ["one.example"]\n'
        '[[sources]]\nname = "Two"\nurl = "https://two.example/feed"\ndomains = ["two.example"]\n',
        encoding="utf-8",
    )


def good_download(source: Source, etag: str, last_modified: str, **options: object) -> Download:
    return Download(FEED.format(host=source.domains[0]).encode())


def forget_request_times() -> None:
    with sqlite3.connect("data/radar.db") as connection:
        connection.execute("UPDATE feeds SET requested_at = '2020-01-01T00:00:00+00:00'")


def stored_sources() -> list[str]:
    rows = sqlite3.connect("data/radar.db").execute("SELECT source FROM items ORDER BY source")
    return [row[0] for row in rows]


def test_second_run_stores_nothing_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "download", good_download)
    result = CliRunner().invoke(cli.app, ["collect"])
    assert result.exit_code == 0
    assert "One: 1 new" in result.output
    assert stored_sources() == ["One", "Two"]

    forget_request_times()
    result = CliRunner().invoke(cli.app, ["collect"])
    assert "One: 0 new, 1 already known" in result.output
    assert stored_sources() == ["One", "Two"]


def test_source_is_not_requested_again_too_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def failing_download(
        source: Source, etag: str, last_modified: str, **options: object
    ) -> Download:
        calls.append(source.name)
        raise FetchError("site is down")

    monkeypatch.setattr(cli, "download", failing_download)
    CliRunner().invoke(cli.app, ["collect"])
    result = CliRunner().invoke(cli.app, ["collect"])
    assert "One: skipped" in result.output
    assert calls == ["One", "Two"]  # failed requests count for the limit too


@pytest.mark.parametrize("error", [FetchError("site is down"), RuntimeError("a bug")])
def test_one_broken_source_does_not_stop_the_others(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    def download(source: Source, etag: str, last_modified: str, **options: object) -> Download:
        if source.name == "One":
            raise error
        return good_download(source, etag, last_modified)

    monkeypatch.setattr(cli, "download", download)
    result = CliRunner().invoke(cli.app, ["collect"])
    assert result.exit_code == 0
    assert stored_sources() == ["Two"]


def test_exit_code_is_1_if_every_source_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def download(source: Source, etag: str, last_modified: str, **options: object) -> Download:
        raise FetchError("site is down")

    monkeypatch.setattr(cli, "download", download)
    result = CliRunner().invoke(cli.app, ["collect"])
    assert result.exit_code == 1
    assert "every source failed" in result.output


def test_unchanged_feed_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "download", lambda *args, **options: Download(None))
    result = CliRunner().invoke(cli.app, ["collect"])
    assert "One: no changes" in result.output


def test_dry_run_uses_no_network_and_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def download(*args: object) -> Download:
        raise AssertionError("dry run must not use the network")

    monkeypatch.setattr(cli, "download", download)
    result = CliRunner().invoke(cli.app, ["collect", "--dry-run"])
    assert result.exit_code == 0
    assert "One: would request https://one.example/feed" in result.output
    assert not Path("data").exists()


def test_redirects_count_for_the_hourly_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = []

    def always_redirect(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(302, headers={"Location": "/again"})

    monkeypatch.setattr(cli, "download", fetch.download)
    monkeypatch.setattr(fetch, "look_up", lambda host: ["93.184.215.14"])
    monkeypatch.setattr(
        fetch, "new_client", lambda: httpx.Client(transport=httpx.MockTransport(always_redirect))
    )
    source = Source(name="One", url="https://one.example/feed", domains=["one.example"])
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    connection = db.open_database(Path("data/radar.db"))
    db.save_request_time(connection, source.url, now)
    db.save_request_time(connection, source.url, now)
    # Two requests are left in this hour: the feed itself and one redirect.
    with pytest.raises(FetchError, match="hourly limit"):
        cli.collect_source(connection, source, now)
    assert len(requests) == 2
    assert not db.is_under_hourly_limit(connection, source.url, now)
