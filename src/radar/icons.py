"""Downloads the small icon of each news site and checks what it really is.

An icon is a file from a stranger, so it gets the same checks as a feed: only allowed
domains, only public IP addresses, and a size limit. We look at the bytes of the file,
because a name such as "icon.png" proves nothing. SVG is refused: it can contain code.
"""

import hashlib
import logging
import sqlite3
from datetime import datetime, timedelta

import httpx

from radar import db
from radar.fetch import FetchError, download
from radar.models import Source

MAX_ICON_BYTES = 50 * 1024
MAX_ICON_SIDE = 512  # pixels
MAX_ICO_IMAGES = 20

# A WordPress site without its own icon sends the WordPress logo. That is not the logo of
# the news site, so we treat it as missing. This is the fingerprint (SHA-256) of the file.
WORDPRESS_LOGO = "6bdb369337ac2496761c6f063bffea0aa6a91d4662279c399071a468251f51f0"

KEEP_ICON = timedelta(days=30)
RETRY_AFTER = timedelta(days=1)  # when we have no icon yet

# The JPEG blocks that contain the width and height: baseline, extended and progressive.
JPEG_SIZE_BLOCKS = {0xC0, 0xC1, 0xC2}
# The blocks that can come before it. All of them have a length. Browsers and this program
# could read other blocks differently, and then we would check the wrong size.
JPEG_OTHER_BLOCKS = {0xC4, 0xDB, 0xDD, 0xFE, *range(0xE0, 0xF0)}


def get_image_type(body: bytes) -> str:
    """Return "png", "jpeg" or "x-icon", or "" if the file is not a correct one of these."""
    if is_png(body):
        return "png"
    if is_jpeg(body):
        return "jpeg"
    if is_ico(body):
        return "x-icon"
    return ""


def is_png(body: bytes) -> bool:
    """A PNG starts with a fixed signature. Then comes IHDR, with the width and height."""
    if len(body) < 33 or body[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        return False
    width = int.from_bytes(body[16:20], "big")
    height = int.from_bytes(body[20:24], "big")
    return is_icon_size(width, height)


def is_jpeg(body: bytes) -> bool:
    """A JPEG is a row of blocks: 255, the kind, the length. We look for the one with the size."""
    if body[:3] != b"\xff\xd8\xff":
        return False
    start = 2
    while start + 9 <= len(body) and body[start] == 0xFF:
        if body[start + 1] in JPEG_SIZE_BLOCKS:
            height = int.from_bytes(body[start + 5 : start + 7], "big")
            width = int.from_bytes(body[start + 7 : start + 9], "big")
            return is_icon_size(width, height)
        length = int.from_bytes(body[start + 2 : start + 4], "big")
        if body[start + 1] not in JPEG_OTHER_BLOCKS or length < 2:
            return False
        start += 2 + length  # the length does not include the first two bytes of the block
    return False


def is_icon_size(width: int, height: int) -> bool:
    """A small file can hold a huge image that fills the memory, so the size is limited."""
    return 1 <= width <= MAX_ICON_SIDE and 1 <= height <= MAX_ICON_SIDE


def is_ico(body: bytes) -> bool:
    """An ICO starts with 0, 1 and a count. Then 16 bytes say where each image is."""
    if body[:4] != b"\x00\x00\x01\x00":
        return False
    count = int.from_bytes(body[4:6], "little")
    list_end = 6 + 16 * count
    if not 1 <= count <= MAX_ICO_IMAGES or len(body) < list_end:
        return False
    for start in range(6, list_end, 16):
        size = int.from_bytes(body[start + 8 : start + 12], "little")
        offset = int.from_bytes(body[start + 12 : start + 16], "little")
        if size == 0 or offset < list_end or offset + size > len(body):
            return False
        image = body[offset : offset + size]
        if not is_png(image) and not is_bitmap(image):
            return False
    return True


def is_bitmap(image: bytes) -> bool:
    """A bitmap in an ICO has a header of 40 bytes, with the width and twice the height."""
    if len(image) < 40 or image[:4] != b"\x28\x00\x00\x00":
        return False
    width = int.from_bytes(image[4:8], "little", signed=True)
    double_height = int.from_bytes(image[8:12], "little", signed=True)
    return is_icon_size(width, double_height // 2)


def needs_icon(connection: sqlite3.Connection, source: Source, now: datetime) -> bool:
    """Say if it is time to ask the site for its icon, and if the hourly limit allows it."""
    image, tried_at = db.get_icon(connection, source.url)
    wait = KEEP_ICON if image else RETRY_AFTER
    is_time = tried_at is None or tried_at <= now - wait
    return is_time and db.is_under_hourly_limit(connection, source.url, now)


def update_icon(connection: sqlite3.Connection, source: Source, now: datetime) -> bool:
    """Download one icon and store it. After a problem, an older icon stays."""
    db.save_icon_try(connection, source.url, now)
    # Every site has its icon at this address, unless it says otherwise in its pages.
    address = str(httpx.URL(source.url).join("/favicon.ico"))
    try:
        icon = download(
            source.model_copy(update={"url": address}),
            max_bytes=MAX_ICON_BYTES,
            may_redirect=lambda: db.take_request(connection, source.url, now),
        )
    except FetchError as error:
        logging.warning("%s: no icon, %s", source.name, error)
        return False
    if not icon.body or not get_image_type(icon.body):
        logging.warning("%s: no icon, the file is not a PNG, a JPEG or an ICO", source.name)
        return False
    if hashlib.sha256(icon.body).hexdigest() == WORDPRESS_LOGO:
        logging.warning("%s: no icon, only the WordPress logo", source.name)
        return False
    db.save_icon(connection, source.url, icon.body)
    return True
