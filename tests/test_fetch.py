"""No test here uses the internet: DNS and the web server are replaced with fakes."""

import socket
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from radar import fetch
from radar.fetch import FetchError, download, find_safe_address, is_allowed_url, parse_feed
from radar.models import Source

SOURCE = Source(name="Test", url="https://news.example/feed", domains=["news.example"])
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
PUBLIC_IP = "93.184.215.14"

Handler = Callable[[httpx.Request], httpx.Response]


def fake_dns(monkeypatch: pytest.MonkeyPatch, addresses: list[str]) -> None:
    monkeypatch.setattr(fetch, "look_up", lambda host: addresses)


def fake_site(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Answer every request with the handler, and return the list of requests."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    fake_dns(monkeypatch, [PUBLIC_IP])
    monkeypatch.setattr(
        fetch, "new_client", lambda: httpx.Client(transport=httpx.MockTransport(answer))
    )
    return requests


def redirect_to(location: str) -> Handler:
    return lambda request: httpx.Response(302, headers={"Location": location})


# --- Which addresses are allowed ---


def test_normal_link_is_allowed() -> None:
    assert is_allowed_url("https://news.example/story?id=1", ["news.example"])


@pytest.mark.parametrize(
    "url",
    [
        "http://news.example/feed",
        "ftp://news.example/feed",
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "https://other.example/feed",
        "https://sub.news.example/feed",
        "https://news.example.evil.example/feed",
        "https://news.example@evil.example/feed",
        "https://user:pass@news.example/feed",
        "https://news.example:8443/feed",
        "https://127.0.0.1/feed",
        "https://[::1]/feed",
        "https://[broken",
        "/feed",
        "",
    ],
)
def test_other_addresses_are_not_allowed(url: str) -> None:
    assert not is_allowed_url(url, ["news.example"])


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",  # cloud servers keep their passwords here
        "0.0.0.0",  # noqa: S104
        "100.64.0.1",
        "224.0.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::",
        "64:ff9b::7f00:1",
        "fec0::1",
        "::7f00:1",
        "::ffff:0:7f00:1",
    ],
)
def test_internal_ip_is_blocked(address: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(monkeypatch, [address])
    with pytest.raises(FetchError, match="not on the public internet"):
        find_safe_address(SOURCE.url, SOURCE.domains)

    # One public address does not help if another one is internal.
    fake_dns(monkeypatch, [PUBLIC_IP, address])
    with pytest.raises(FetchError, match="not on the public internet"):
        find_safe_address(SOURCE.url, SOURCE.domains)


def test_ipv4_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_dns(monkeypatch, ["2606:4700::1111", PUBLIC_IP])
    assert find_safe_address(SOURCE.url, SOURCE.domains) == PUBLIC_IP


def test_unknown_host_gives_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError

    monkeypatch.setattr("socket.getaddrinfo", fail)
    with pytest.raises(FetchError, match="cannot find the address of news.example"):
        download(SOURCE)


# --- Downloading ---


def test_download_connects_to_the_checked_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(
        monkeypatch, lambda request: httpx.Response(200, content=b"ok", headers={"ETag": '"1"'})
    )
    result = download(SOURCE)
    assert result.body == b"ok"
    assert result.etag == '"1"'
    assert requests[0].url.host == PUBLIC_IP
    assert requests[0].headers["Host"] == "news.example"
    assert requests[0].extensions["sni_hostname"] == "news.example"
    assert requests[0].headers["User-Agent"].startswith("GeoNewsRadar/")


def test_ipv6_address_works(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, lambda request: httpx.Response(200, content=b"ok"))
    fake_dns(monkeypatch, ["2606:4700::1111"])
    assert download(SOURCE).body == b"ok"
    assert str(requests[0].url) == "https://[2606:4700::1111]/feed"


def test_unchanged_feed_is_not_downloaded_again(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, lambda request: httpx.Response(304))
    result = download(SOURCE, etag='"1"', last_modified="Thu, 24 Dec 2026 08:00:00 GMT")
    assert result.body is None
    assert requests[0].headers["If-None-Match"] == '"1"'
    assert requests[0].headers["If-Modified-Since"] == "Thu, 24 Dec 2026 08:00:00 GMT"


def test_good_redirect_is_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/feed":
            return httpx.Response(301, headers={"Location": "/new-feed"})
        return httpx.Response(200, content=b"ok")

    requests = fake_site(monkeypatch, handler)
    assert download(SOURCE).body == b"ok"
    assert [request.url.path for request in requests] == ["/feed", "/new-feed"]


@pytest.mark.parametrize(
    "location",
    [
        "http://news.example/feed",
        "https://evil.example/feed",
        "//evil.example/feed",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
    ],
)
def test_bad_redirect_is_blocked(location: str, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, redirect_to(location))
    with pytest.raises(FetchError, match="address is not allowed"):
        download(SOURCE)
    assert len(requests) == 1  # the bad address was never opened


def test_redirect_checks_the_ip_again(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, redirect_to("/other"))
    answers = iter([[PUBLIC_IP], ["127.0.0.1"]])
    monkeypatch.setattr(fetch, "look_up", lambda host: next(answers))
    with pytest.raises(FetchError, match="not on the public internet"):
        download(SOURCE)
    assert len(requests) == 1


def test_three_redirects_at_most(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, redirect_to("/again"))
    with pytest.raises(FetchError, match="more than 3 redirects"):
        download(SOURCE)
    assert len(requests) == 4  # the first request and 3 redirects


def test_reading_stops_at_the_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = []

    class EndlessAnswer(httpx.SyncByteStream):
        def __iter__(self):  # type: ignore[no-untyped-def]
            while True:
                sent.append(1)
                yield b"x" * 1024 * 1024

    fake_site(monkeypatch, lambda request: httpx.Response(200, stream=EndlessAnswer()))
    with pytest.raises(FetchError, match="larger than"):
        download(SOURCE)
    assert len(sent) == 6  # stopped just after 5 MB


def test_smaller_limit_for_icons_works(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_site(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 11))
    with pytest.raises(FetchError, match="larger than 10 bytes"):
        download(SOURCE, max_bytes=10)
    assert download(SOURCE, max_bytes=11).body == b"x" * 11


def test_slow_download_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    # No single wait is long, but together they are. The headers can be this slow too, and
    # then there is no answer to look at yet.
    def slow_site(request: httpx.Request) -> httpx.Response:
        for _ in range(30):
            time.sleep(0.1)
        return httpx.Response(200, content=b"ok")

    fake_site(monkeypatch, slow_site)
    monkeypatch.setattr(fetch, "TOTAL_SECONDS", 0.3)
    start = time.monotonic()
    with pytest.raises(FetchError, match="took longer than 0.3 seconds"):
        download(SOURCE)
    assert time.monotonic() - start < 2


def test_redirects_need_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = fake_site(monkeypatch, redirect_to("/again"))
    with pytest.raises(FetchError, match="hourly limit"):
        download(SOURCE, may_redirect=lambda: False)
    assert len(requests) == 1


def test_client_has_safe_settings() -> None:
    with fetch.new_client() as client:
        assert client.timeout == httpx.Timeout(10)
        assert client.follow_redirects is False
        assert client.trust_env is False


def test_compressed_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_site(
        monkeypatch,
        lambda request: httpx.Response(
            200, stream=httpx.ByteStream(b"x"), headers={"Content-Encoding": "gzip"}
        ),
    )
    with pytest.raises(FetchError, match="compressed"):
        download(SOURCE)


def test_error_status_and_timeout_become_fetch_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_site(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(FetchError, match="status 500"):
        download(SOURCE)

    def too_slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer")

    fake_site(monkeypatch, too_slow)
    with pytest.raises(FetchError, match="ReadTimeout"):
        download(SOURCE)


# --- Reading the feed ---


def make_feed(items: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f"<channel><title>Test</title>{items}</channel></rss>"
    ).encode()


def test_georgian_feed_is_read() -> None:
    feed = make_feed(
        "<item><title>ახალი &#8220;ამბავი&#8221;</title><link>https://news.example/1</link>"
        "<pubDate>Thu, 24 Dec 2026 13:23:49 +0400</pubDate>"
        "<description><![CDATA[<p>მოკლე <b>აღწერა</b></p>]]></description></item>"
    )
    items, skipped = parse_feed(feed, SOURCE, NOW)
    assert skipped == 0
    assert items[0].source == "Test"
    assert items[0].title == "ახალი “ამბავი”"
    assert items[0].link == "https://news.example/1"
    assert items[0].description == "მოკლე აღწერა"
    assert items[0].published_at == datetime(2026, 12, 24, 9, 23, 49, tzinfo=UTC)


@pytest.mark.parametrize("description", ["", "<description>მოკლე</description>"])
def test_full_article_is_never_kept(description: str) -> None:
    feed = make_feed(
        "<item><title>ამბავი</title><link>https://news.example/1</link>"
        f"<content:encoded>სრული სტატია</content:encoded>{description}</item>"
    )
    items, _ = parse_feed(feed, SOURCE, NOW)
    assert items[0].description == ("მოკლე" if description else "")


@pytest.mark.parametrize(
    "link", ["https://evil.example/1", "http://news.example/1", "javascript:alert(1)", ""]
)
def test_item_with_bad_link_is_skipped(link: str) -> None:
    feed = make_feed(
        f"<item><title>ცუდი</title><link>{link}</link></item>"
        "<item><title>კარგი</title><link>https://news.example/2</link></item>"
    )
    items, skipped = parse_feed(feed, SOURCE, NOW)
    assert [item.title for item in items] == ["კარგი"]
    assert skipped == 1


@pytest.mark.parametrize(
    "date", ["", "<pubDate>nonsense</pubDate>", "<pubDate>Fri, 01 Jan 2100 00:00:00 GMT</pubDate>"]
)
def test_missing_wrong_or_future_date_becomes_now(date: str) -> None:
    feed = make_feed(f"<item><title>ა</title><link>https://news.example/1</link>{date}</item>")
    items, _ = parse_feed(feed, SOURCE, NOW)
    assert items[0].published_at == NOW


def test_number_of_items_is_limited() -> None:
    feed = make_feed("<item><title>ა</title><link>https://news.example/1</link></item>" * 150)
    items, _ = parse_feed(feed, SOURCE, NOW)
    assert len(items) == 100


XXE = b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY file SYSTEM "file:///C:/Windows/win.ini">]>
<rss version="2.0"><channel><item><title>&file;</title></item></channel></rss>"""

BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE rss [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]>
<rss version="2.0"><channel><item><title>&b;</title></item></channel></rss>"""


@pytest.mark.parametrize(
    "body",
    [
        XXE,
        BILLION_LAUGHS,
        b"<!DOCTYPE rss SYSTEM 'https://evil.example/x.dtd'><rss></rss>",
        b"<rss><channel><item></rss>",
        b"<?xml version='1.0' encoding='no-such-encoding'?><rss></rss>",
        b"not xml",
        b"",
    ],
)
def test_dangerous_or_broken_xml_is_refused(body: bytes) -> None:
    with pytest.raises(FetchError, match="bad XML"):
        parse_feed(body, SOURCE, NOW)


# Each of these small feeds kept an older version of the program busy for a minute or longer.
@pytest.mark.parametrize(
    "items",
    [
        "<item><title>" + "&lt;a " * 16_000 + "</title></item>",
        "<item><title>a</title><description>" + "&lt;!--" * 200_000 + "</description></item>",
        "<item>" + "<a/>" * 100_000 + "<content:encoded/>" * 50_000 + "</item>",
        '<item><title>a</title><guid isPermaLink="' + "&lt;!--" * 200_000 + '"/></item>',
        "<item><title>a</title><link>https://news.example/1</link></item>" * 20_000,
        "<item>" + "".join(f"<category>{n}</category>" for n in range(100_000)) + "</item>",
        "".join(f"<category>{n}</category>" for n in range(100_000)),
    ],
)
def test_strange_feed_does_not_stop_the_program(items: str) -> None:
    start = time.monotonic()
    parse_feed(make_feed(items), SOURCE, NOW)
    assert time.monotonic() - start < 10


def test_too_many_tags_inside_each_other_are_refused() -> None:
    with pytest.raises(FetchError, match="too many tags"):
        parse_feed(make_feed("<a>" * 50_000 + "</a>" * 50_000), SOURCE, NOW)


def test_long_namespace_is_refused() -> None:
    # The parser copies the namespace into every tag name: 5 MB could become 100 GB.
    tags = "".join(f"<a{number}/>" for number in range(200))
    with pytest.raises(FetchError, match="namespace is too long"):
        parse_feed(f'<rss xmlns="{"a" * 100_000}">{tags}</rss>'.encode(), SOURCE, NOW)


def test_item_that_breaks_the_html_parser_does_not_stop_the_others() -> None:
    good = "<item><title>ა</title><link>https://news.example/1</link></item>"
    for text in ("<title>&lt;![x[</title>", "<title>ბ</title><description>&lt;![x[</description>"):
        bad = f"<item>{text}<link>https://news.example/2</link></item>"
        items, _ = parse_feed(make_feed(bad + good), SOURCE, NOW)
        assert "https://news.example/1" in [item.link for item in items]


def test_atom_and_rss1_items_are_read() -> None:
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>ა</title>
        <link rel="replies" href="https://news.example/comments"/>
        <link href="https://news.example/1"/><summary type="xhtml"><p>ბ <b>გ</b></p></summary>
        <published>2026-12-24T10:00:00Z</published></entry></feed>"""
    rss1 = """<r:RDF xmlns:r="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
        xmlns="http://purl.org/rss/1.0/"><item><title>ა</title>
        <link>https://news.example/1</link><description>ბ გ</description></item></r:RDF>"""
    for feed in (atom, rss1):
        items, skipped = parse_feed(feed.encode(), SOURCE, NOW)
        assert skipped == 0
        assert [(item.title, item.link, item.description) for item in items] == [
            ("ა", "https://news.example/1", "ბ გ")
        ]
    assert parse_feed(atom.encode(), SOURCE, NOW)[0][0].published_at.hour == 10


def test_strange_header_does_not_stop_the_program() -> None:
    # A real local server, because the fake transport does not read headers.
    with socket.create_server(("127.0.0.1", 0)) as server:

        def answer() -> None:
            connection, _ = server.accept()
            with connection:
                connection.recv(10_000)
                connection.sendall(b"HTTP/1.1 200 OK\r\nX:" + b" " * 90_000 + b"\x00\r\n\r\n")
                time.sleep(0.2)

        threading.Thread(target=answer, daemon=True).start()
        start = time.monotonic()
        with pytest.raises(httpx.HTTPError), fetch.new_client() as client:
            client.get(f"http://127.0.0.1:{server.getsockname()[1]}/")
        assert time.monotonic() - start < 5
