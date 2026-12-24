"""Downloads RSS feeds safely and reads the news items in them.

The danger is called SSRF: a bad link or redirect could make our program open an
address inside the local network. So every address is checked before it is opened.
"""

import io
import ipaddress
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice

# The reading is done by defusedxml. These four cannot read XML.
from xml.etree.ElementTree import Element, ParseError, SubElement, tostring  # nosec B405

import defusedxml.ElementTree
import feedparser
import httpcore
import httpx

from radar.clean import MAX_INPUT, clean_text
from radar.models import MAX_DESCRIPTION, MAX_LINK, MAX_TITLE, NewsItem, Source

USER_AGENT = "GeoNewsRadar/0.1 (RSS reader)"
TIMEOUT_SECONDS = 10  # the longest wait for the next piece of an answer
TOTAL_SECONDS = 30  # the longest time for a whole download, redirects included
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
MAX_ITEMS = 100
MAX_NAMESPACE = 200

# One strange header line of 100 KB keeps the HTTP library busy for a minute, and nothing can
# interrupt it. So all headers of an answer together can have 16 KB (the default is 100 KB).
httpcore.HTTP11Connection.MAX_INCOMPLETE_EVENT_SIZE = 16 * 1024

REDIRECT_CODES = {301, 302, 303, 307, 308}

# All normal IPv6 addresses of the internet. Others can be local, or lead to an IPv4 address
# that is hidden inside them.
PUBLIC_IPV6 = ipaddress.ip_network("2000::/3")

# The names of the tags in RSS 2.0, RSS 1.0 and Atom.
RSS1 = "{http://purl.org/rss/1.0/}"
ATOM = "{http://www.w3.org/2005/Atom}"
ITEM_TAGS = {"item", f"{RSS1}item", f"{ATOM}entry"}
KEPT_TAGS = {
    *("title", "link", "guid", "description", "pubDate"),
    *(f"{RSS1}title", f"{RSS1}link", f"{RSS1}description"),
    *(f"{ATOM}title", f"{ATOM}link", f"{ATOM}id", f"{ATOM}summary", f"{ATOM}published"),
}


class FetchError(Exception):
    """A feed could not be downloaded or read."""


@dataclass
class Download:
    """The answer of a news site. The body is None if nothing changed since last time."""

    body: bytes | None
    etag: str = ""
    last_modified: str = ""


def is_allowed_url(url: str, domains: list[str]) -> bool:
    """Accept only https links to the listed domains, without a password or a special port."""
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    return (
        parsed.scheme == "https"
        and parsed.host in domains
        and parsed.port is None  # None means the normal https port, 443
        and not parsed.userinfo
    )


def look_up(host: str) -> list[str]:
    """Ask DNS for the IP addresses of a host."""
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise FetchError(f"cannot find the address of {host}") from None
    return [str(answer[4][0]) for answer in answers]


def is_public(address: str) -> bool:
    """Say if an IP address is on the public internet, not in a local network."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip not in PUBLIC_IPV6:
        return False
    return ip.is_global and not ip.is_multicast


def find_safe_address(url: str, domains: list[str]) -> str:
    """Check a URL and return the IP address to connect to."""
    if not is_allowed_url(url, domains):
        raise FetchError(f"address is not allowed: {url[:200]!r}")
    addresses = look_up(httpx.URL(url).host)
    if not addresses or not all(is_public(address) for address in addresses):
        raise FetchError(f"address is not on the public internet: {url[:200]!r}")
    # Prefer IPv4 (no colon), because not every computer has an IPv6 connection.
    return min(addresses, key=lambda address: ":" in address)


def new_client() -> httpx.Client:
    # trust_env=False: ignore proxy settings, because a proxy would skip our address check.
    return httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=False)


def download(
    source: Source,
    etag: str = "",
    last_modified: str = "",
    max_bytes: int = MAX_BYTES,
    may_redirect: Callable[[], bool] = lambda: True,
) -> Download:
    """Download a feed or an icon. Every redirect passes the same checks as the first address.

    may_redirect() counts one more request, or says no at the hourly limit of the source.
    """
    # "identity" means: no compression, so a small answer cannot grow into a huge one.
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    url = source.url
    deadline = time.monotonic() + TOTAL_SECONDS
    for number in range(MAX_REDIRECTS + 1):
        if number > 0 and not may_redirect():
            raise FetchError("a redirect would pass the hourly limit of this source")
        answer = request_in_time(url, source.domains, headers, max_bytes, deadline)
        if isinstance(answer, Download):
            if answer.body is None:  # nothing changed, so the old values stay
                return Download(None, etag, last_modified)
            return answer
        url = answer
    raise FetchError(f"more than {MAX_REDIRECTS} redirects")


def request_in_time(
    url: str, domains: list[str], headers: dict[str, str], max_bytes: int, deadline: float
) -> Download | str:
    """Call request_once(), but stop waiting for it at the deadline.

    A server can send one letter every few seconds, and then no single wait is too long. So the
    request runs in its own thread. "daemon" means that it cannot keep the program open.
    """
    result: Future[Download | str] = Future()

    def work() -> None:
        try:
            result.set_result(request_once(url, domains, headers, max_bytes))
        except Exception as error:
            result.set_exception(error)

    threading.Thread(target=work, daemon=True).start()
    try:
        return result.result(timeout=max(deadline - time.monotonic(), 0))
    except TimeoutError:
        raise FetchError(f"the download took longer than {TOTAL_SECONDS} seconds") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        # The text can come from the site. "!r" makes strange characters visible.
        details = str(error)[:200]
        raise FetchError(f"download failed: {type(error).__name__}: {details!r}") from error


def request_once(
    url: str, domains: list[str], headers: dict[str, str], max_bytes: int
) -> Download | str:
    """Make one request. Return the answer, or the next address if it is a redirect."""
    address = find_safe_address(url, domains)
    parsed = httpx.URL(url)
    # Connect to the IP address that we checked. With the host name, DNS would be
    # asked again and could give another address. "Host" and "sni_hostname" tell
    # the server which site we want, and the certificate is checked for that name.
    # Each request has its own client, so sites on one IP never share a connection.
    with (
        new_client() as client,
        client.stream(
            "GET",
            parsed.copy_with(host=address),
            headers={**headers, "Host": parsed.host},
            extensions={"sni_hostname": parsed.host},
        ) as response,
    ):
        if response.status_code in REDIRECT_CODES:
            return str(parsed.join(response.headers.get("Location", "")))
        if response.status_code == 304:  # "Not Modified"
            return Download(None)
        if response.status_code != 200:
            raise FetchError(f"the site answered with status {response.status_code}")
        return Download(
            read_body(response, max_bytes),
            safe_header(response, "ETag"),
            safe_header(response, "Last-Modified"),
        )


def read_body(response: httpx.Response, max_bytes: int) -> bytes:
    """Read the answer piece by piece, and stop at the size limit."""
    if response.headers.get("Content-Encoding", "identity") != "identity":
        raise FetchError("the answer is compressed, but we asked for no compression")
    body = b""
    for chunk in response.iter_bytes():
        body += chunk
        if len(body) > max_bytes:
            raise FetchError(f"the answer is larger than {max_bytes} bytes")
    return body


def safe_header(response: httpx.Response, name: str) -> str:
    """Return a header that we will send back next time, or "" if it looks strange."""
    value: str = response.headers.get(name, "")
    return value if value.isascii() and len(value) <= 200 else ""


def parse_feed(body: bytes, source: Source, now: datetime) -> tuple[list[NewsItem], int]:
    """Read the items of a feed. Also return how many bad items were skipped."""
    try:
        # A DTD can define entities that read local files or fill the memory.
        parser = defusedxml.ElementTree.DefusedXMLParser(forbid_dtd=True)
        parser.parser.StartNamespaceDeclHandler = check_namespace
        parser.feed(body)
        root = parser.close()
    except (ParseError, ValueError, LookupError) as error:
        # defusedxml errors are ValueErrors. LookupError means an unknown text encoding.
        raise FetchError(f"bad XML: {type(error).__name__}") from error

    try:
        small_body = tostring(make_small(root), encoding="utf-8")
    except RecursionError:
        raise FetchError("bad XML: too many tags inside each other") from None
    # BytesIO, because feedparser would treat plain text as a file name or a URL.
    feed = feedparser.parse(io.BytesIO(small_body))

    items = []
    skipped = 0
    for entry in feed.entries[:MAX_ITEMS]:
        title = clean_text(entry.get("title", ""), MAX_TITLE)
        link = entry.get("link", "")
        if not title or len(link) > MAX_LINK or not is_allowed_url(link, source.domains):
            skipped += 1
            continue
        items.append(
            NewsItem(
                source=source.name,
                title=title,
                link=link,
                published_at=read_date(entry.get("published_parsed"), now),
                description=clean_text(entry.get("summary", ""), MAX_DESCRIPTION),
            )
        )
    return items, skipped


def check_namespace(prefix: str | None, address: str) -> None:
    """Refuse a long namespace. The parser copies it into the name of every tag, so a feed of
    5 MB could fill the memory."""
    if len(address or "") > MAX_NAMESPACE:
        raise FetchError("bad XML: a namespace is too long")


def make_small(root: Element) -> Element:
    """Copy only what we need: the first items, and in each one a few short plain texts.

    Many tags or strange texts take feedparser minutes or hours, so it must never see them.
    Full articles are left out too, because their tags are not in the list.
    """
    small = Element(root.tag, {"version": "2.0"})
    items = (tag for tag in root.iter() if tag.tag in ITEM_TAGS)
    for item in islice(items, MAX_ITEMS):
        small_item = SubElement(small, item.tag)
        done = set()
        for child in item:
            # Atom has more kinds of links, for example to the comments.
            is_other_link = child.get("rel", "alternate") != "alternate"
            if child.tag not in KEPT_TAGS or child.tag in done or is_other_link:
                continue
            done.add(child.tag)
            attributes: dict[str, str] = {
                name: child.attrib[name][:MAX_INPUT]
                for name in ("href", "isPermaLink", "type")
                if name in child.attrib
            }
            text = "".join(islice(child.itertext(), MAX_INPUT))[:MAX_INPUT]
            SubElement(small_item, child.tag, attributes).text = text
    return small


def read_date(parsed: time.struct_time | None, now: datetime) -> datetime:
    """Convert the date from feedparser (always UTC). Use "now" if it is missing or wrong."""
    if parsed is None:
        return now
    try:
        published = datetime(*parsed[:6], tzinfo=UTC)
    except ValueError:
        return now
    return min(published, now)  # news cannot come from the future
