"""Icons come from strangers, so every trick here must end with no icon."""

import hashlib
import sqlite3
import struct
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from radar import db, fetch, icons
from radar.icons import get_image_type, needs_icon, update_icon
from radar.models import Source

SOURCE = Source(name="Test", url="https://news.example/rss/feed", domains=["news.example"])
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
PUBLIC_IP = "93.184.215.14"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def make_png(width: int = 32, height: int = 32) -> bytes:
    header = b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + header + b"\x00" * 20


def make_jpeg(width: int = 32, height: int = 32, kind: int = 0xC0) -> bytes:
    """The beginning of a JPEG: the JFIF block, and then the block with the size."""
    jfif = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    size = b"\xff" + bytes([kind]) + struct.pack(">HBHH", 11, 8, height, width) + b"\x00" * 4
    return b"\xff\xd8" + jfif + size + b"\x00" * 20


def make_ico(image: bytes, offset: int = 22, size: int | None = None, count: int = 1) -> bytes:
    size = len(image) if size is None else size
    entry = struct.pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, size, offset)
    return struct.pack("<HHH", 0, 1, count) + entry + image


def make_bitmap(width: int = 16, height: int = 16) -> bytes:
    """The header of a bitmap in an ICO. It holds the height twice, for the picture and its mask."""
    return struct.pack("<Iii", 40, width, 2 * height) + b"\x00" * 60


BITMAP = make_bitmap()


@pytest.fixture
def connection() -> sqlite3.Connection:
    return db.open_database(Path("data/radar.db"))


def fake_site(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    """Replace DNS and the web server, but use the real safe fetcher."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    monkeypatch.setattr(fetch, "look_up", lambda host: [PUBLIC_IP])
    monkeypatch.setattr(
        fetch, "new_client", lambda: httpx.Client(transport=httpx.MockTransport(answer))
    )
    return requests


# --- What the file really is ---


def test_png_jpeg_and_ico_are_accepted() -> None:
    assert get_image_type(make_png()) == "png"
    assert get_image_type(make_jpeg()) == "jpeg"
    assert get_image_type(make_jpeg(kind=0xC2)) == "jpeg"  # progressive
    assert get_image_type(make_ico(BITMAP)) == "x-icon"
    assert get_image_type(make_ico(make_png())) == "x-icon"


@pytest.mark.parametrize(
    "body",
    [
        b"",
        SVG,
        b'<?xml version="1.0"?>' + SVG,
        b"<html>not found</html>",
        b"\xff\xd8\xff",  # only the first bytes of a JPEG
        b"\xff\xd8\xff" + SVG,
        b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 50,  # a JPEG without a size
        b"\xff\xd8" + b"\xff\xe0\x00\x00" * 50,  # blocks without a length
        make_jpeg()[:28],  # cut in the middle of the size
        make_jpeg(kind=0xC4),  # another kind of block
        make_jpeg(width=0),
        make_jpeg(width=50_000),
        make_jpeg(height=50_000),
        b"GIF89a" + b"\x00" * 50,
        b"\x89PNG\r\n\x1a\n",  # only the signature
        b"\x89PNG\r\n\x1a\n" + SVG,
        make_png(width=0),
        make_png(width=50_000, height=50_000),  # a small file that needs a lot of memory
        make_ico(SVG),  # the right start, but something else inside
        make_ico(make_bitmap(width=60_000)),
        make_ico(make_bitmap(height=60_000)),
        make_ico(make_bitmap(width=0)),
        make_ico(make_bitmap(width=-16)),
        make_ico(BITMAP[:20]),
        make_ico(BITMAP, offset=9999),
        make_ico(BITMAP, offset=0),
        make_ico(BITMAP, size=9999),
        make_ico(BITMAP, size=0),
        make_ico(BITMAP, count=0),
        make_ico(BITMAP, count=500),
        make_ico(make_png(width=50_000)),
        b"\x00\x00\x01\x00",
        b"\x00\x00\x02\x00" + make_ico(BITMAP)[4:],  # a mouse cursor, not an icon
    ],
)
def test_other_files_are_refused(body: bytes) -> None:
    assert get_image_type(body) == ""


# --- Downloading ---


def test_icon_is_downloaded_from_the_site_and_stored(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The wrong Content-Type does not matter, because we check the bytes.
    requests = fake_site(
        monkeypatch,
        lambda request: httpx.Response(
            200, content=make_png(), headers={"Content-Type": "text/html"}
        ),
    )
    assert update_icon(connection, SOURCE, NOW)
    assert db.get_icon(connection, SOURCE.url) == (make_png(), NOW)
    assert requests[0].url.path == "/favicon.ico"
    assert requests[0].url.host == PUBLIC_IP  # the address that was checked
    assert requests[0].headers["Host"] == "news.example"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404),
        httpx.Response(200, content=b""),
        httpx.Response(200, content=SVG, headers={"Content-Type": "image/png"}),
        httpx.Response(200, content=make_png() + b"x" * icons.MAX_ICON_BYTES),
        httpx.Response(302, headers={"Location": "https://images.example/icon.png"}),
        httpx.Response(302, headers={"Location": "http://news.example/icon.png"}),
        httpx.Response(302, headers={"Location": "https://127.0.0.1/icon.png"}),
    ],
)
def test_bad_answer_gives_no_icon_and_keeps_the_old_one(
    answer: httpx.Response, connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = fake_site(monkeypatch, lambda request: answer)
    assert not update_icon(connection, SOURCE, NOW)
    assert len(requests) == 1  # a forbidden redirect is never opened
    assert db.get_icon(connection, SOURCE.url) == (b"", NOW)

    db.save_icon(connection, SOURCE.url, make_png())
    assert not update_icon(connection, SOURCE, NOW)
    assert db.get_icon(connection, SOURCE.url)[0] == make_png()


def test_jpeg_icon_is_stored_even_if_its_name_is_ico(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_site(monkeypatch, lambda request: httpx.Response(200, content=make_jpeg()))
    assert update_icon(connection, SOURCE, NOW)
    assert db.get_icon(connection, SOURCE.url)[0] == make_jpeg()


def test_icon_on_an_internal_address_is_not_requested(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = fake_site(monkeypatch, lambda request: httpx.Response(200, content=make_png()))
    monkeypatch.setattr(fetch, "look_up", lambda host: ["192.168.1.1"])
    assert not update_icon(connection, SOURCE, NOW)
    assert requests == []


def test_wordpress_logo_is_not_the_logo_of_the_site(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(icons, "WORDPRESS_LOGO", hashlib.sha256(make_png()).hexdigest())
    fake_site(monkeypatch, lambda request: httpx.Response(200, content=make_png()))
    assert not update_icon(connection, SOURCE, NOW)
    assert db.get_icon(connection, SOURCE.url)[0] == b""


# --- How often we ask ---


def test_icon_is_asked_for_again_only_after_a_while(connection: sqlite3.Connection) -> None:
    assert needs_icon(connection, SOURCE, NOW)
    db.save_icon_try(connection, SOURCE.url, NOW)
    assert not needs_icon(connection, SOURCE, NOW + timedelta(hours=23))
    assert needs_icon(connection, SOURCE, NOW + timedelta(days=1))

    db.save_icon(connection, SOURCE.url, make_png())
    assert not needs_icon(connection, SOURCE, NOW + timedelta(days=29))
    assert needs_icon(connection, SOURCE, NOW + timedelta(days=30))


def test_feeds_and_icons_share_the_hourly_limit(connection: sqlite3.Connection) -> None:
    for minutes in (0, 15, 30, 45):
        db.save_request_time(connection, SOURCE.url, NOW + timedelta(minutes=minutes))
    assert not needs_icon(connection, SOURCE, NOW + timedelta(minutes=59))
    assert needs_icon(connection, SOURCE, NOW + timedelta(minutes=60))

    # The icon was the fourth request of this hour, so the feed has to wait longer.
    db.save_icon_try(connection, SOURCE.url, NOW + timedelta(minutes=60))
    assert not db.may_request(connection, SOURCE.url, NOW + timedelta(minutes=74))
    assert db.may_request(connection, SOURCE.url, NOW + timedelta(minutes=75))
    assert db.may_request(connection, "https://other.example/feed", NOW)


def test_redirect_of_an_icon_counts_for_the_hourly_limit(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = fake_site(
        monkeypatch, lambda request: httpx.Response(302, headers={"Location": "/again"})
    )
    for _ in range(2):
        db.save_request_time(connection, SOURCE.url, NOW)
    assert not update_icon(connection, SOURCE, NOW)
    assert len(requests) == 2  # the icon and one redirect, together 4 in this hour


@pytest.mark.parametrize(
    "start",
    [
        b"\xff\x01\x00\x40",  # block 01 has no length, but it looks like 64
        b"\xff",  # an extra 255 before the block with the size
    ],
)
def test_jpeg_cannot_hide_its_real_size(start: bytes) -> None:
    # A browser finds the huge size. An older version of this program found the small one.
    huge = make_jpeg(23_000, 23_000)[20:]
    small = make_jpeg()[20:]
    for gap in (*range(80), 49_153 - len(huge)):
        assert get_image_type(b"\xff\xd8" + start + huge + b"\x00" * gap + small) == ""
