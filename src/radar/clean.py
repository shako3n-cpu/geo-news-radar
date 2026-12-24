"""Turns HTML into short plain text."""

import re
import unicodedata
from html.parser import HTMLParser

# Longer input is cut before parsing, so a huge text cannot slow the program down.
MAX_INPUT = 50_000

# These tags start a new line on a page, so the words around them need a space.
BLOCK_TAGS = {"p", "br", "div", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6"}

# WordPress adds this line to the end of RSS descriptions, in one of two forms.
WORDPRESS_ENDING = re.compile(r"The post .{0,1000} (appeared first|first appeared) on .{0,200}$")


class TextCollector(HTMLParser):
    """Python's HTML parser calls these methods for every tag and every piece of text."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.inside_code = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.inside_code = True
        elif tag in BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.inside_code = False
        elif tag in BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.inside_code:
            self.parts.append(data)


def clean_text(html: str, limit: int) -> str:
    """Return the plain text of some HTML, not longer than the limit."""
    collector = TextCollector()
    collector.feed(html[:MAX_INPUT])
    collector.close()
    text = "".join(collector.parts)

    # Remove invisible characters (category "C"), for example those that reverse the text.
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c)[0] != "C")
    text = " ".join(text.split())  # many spaces and new lines become one space
    text = WORDPRESS_ENDING.sub("", text).strip()
    return shorten(text, limit)


def shorten(text: str, limit: int) -> str:
    """Cut a long text at the end of a word and add "…"."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut + "…"
