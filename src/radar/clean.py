"""Turns HTML into short plain text."""

import re
import unicodedata
from html.parser import HTMLParser

# Longer input is cut before parsing. Python's HTML parser needs more than a minute for 50,000
# characters of "<a <a <a", but only a moment for 5,000.
MAX_INPUT = 5_000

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
    try:
        collector.feed(html[:MAX_INPUT])
        collector.close()
    except AssertionError:
        # Python 3.12 gives up on text such as "<![x[". One bad item must not stop the feed.
        return ""
    text = make_one_line("".join(collector.parts))
    text = WORDPRESS_ENDING.sub("", text).strip()
    return shorten(text, limit)


def make_one_line(text: str) -> str:
    """Remove invisible characters, and turn many spaces and new lines into one space."""
    # Category "C" has the characters that reverse the text or control the terminal. "M" has the
    # marks above and below letters. Telegram removes some of them, so they could hide a link.
    # NFC first turns a letter with a normal mark, such as "é", into one character.
    text = unicodedata.normalize("NFC", text)
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c)[0] not in "CM")
    return " ".join(text.split())


def shorten(text: str, limit: int) -> str:
    """Cut a long text at the end of a word and add "…"."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut + "…"
