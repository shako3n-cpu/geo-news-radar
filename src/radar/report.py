"""Builds the HTML report: one local file that loads nothing from the internet.

Jinja2 escapes all news text, so a title with "<script>" is shown as text. The Content
Security Policy is a second wall: the browser runs only our own script and uses only our
own styles. It knows them by their hash, a kind of fingerprint.
"""

import base64
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from importlib.resources import files
from typing import get_args

from jinja2 import Environment, StrictUndefined
from markupsafe import Markup

from radar.dedupe import WINDOW
from radar.icons import get_image_type
from radar.models import AnalyzedItem, Topic
from radar.words import GEORGIAN_TIME, TOPIC_EMOJI, format_date

BADGE_COLORS = 6  # .color0 to .color5 in report.css


@dataclass
class SourceView:
    """What the page needs to know about a news site."""

    number: int  # the filter buttons use it
    name: str
    icon: str  # the image itself, written as text ("data:image/png;base64,..."), or ""

    @property
    def letter(self) -> str:
        return self.name[0].upper()

    @property
    def color(self) -> int:
        # It depends only on the name, so a site has the same colour in every report.
        return sum(self.name.encode()) % BADGE_COLORS


@dataclass
class LinkView:
    source: SourceView
    address: str


@dataclass
class Card:
    """One story. If several sites wrote about it, the title is from the first of them."""

    title: str
    link: str
    summary: str
    time: str
    links: list[LinkView]


@dataclass
class TopicView:
    name: str
    emoji: str
    cards: list[Card] = field(default_factory=list)


@dataclass
class Numbers:
    """Statistics that the report cannot count itself."""

    ads: int
    unsure: int
    off_topic: int  # left out by the topic filter
    cost: float
    tokens: int


def to_data_address(image: bytes) -> str:
    """Write an icon as text, so that it can be inside the page. Return "" if it is not one."""
    image_type = get_image_type(image)
    if not image_type:
        return ""
    return f"data:image/{image_type};base64,{base64.b64encode(image).decode()}"


def read_template(name: str) -> str:
    return files("radar").joinpath("templates", name).read_text(encoding="utf-8")


def make_policy(style: str, script: str) -> str:
    """Forbid everything except our own style, our own script and the icons in the page."""

    def fingerprint(text: str) -> str:
        return base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()

    return (
        f"default-src 'none'; style-src 'sha256-{fingerprint(style)}'; "
        f"script-src 'sha256-{fingerprint(script)}'; img-src data:; "
        "base-uri 'none'; form-action 'none'"
    )


def make_card(story: list[AnalyzedItem], sources: dict[str, SourceView]) -> Card:
    first = story[0]
    # The links come from the database. Two items from one site need only one link.
    links: dict[str, LinkView] = {}
    for item in story:
        links.setdefault(item.source, LinkView(sources[item.source], item.link))
    return Card(
        title=first.title,
        link=first.link,
        summary=first.summary_ka,
        time=f"{first.published_at.astimezone(GEORGIAN_TIME):%d.%m, %H:%M}",
        links=list(links.values()),
    )


def build_report(
    stories: list[list[AnalyzedItem]], icons: dict[str, bytes], numbers: Numbers, now: datetime
) -> str:
    """Return the whole page. The keys of "icons" are the names of the sources."""
    names = sorted({item.source for story in stories for item in story})
    sources = {
        name: SourceView(number, name, to_data_address(icons.get(name, b"")))
        for number, name in enumerate(names)
    }
    topics = {topic: TopicView(topic, TOPIC_EMOJI[topic]) for topic in get_args(Topic)}
    # The newest stories come first.
    for story in sorted(stories, key=lambda story: story[0].published_at, reverse=True):
        topics[story[0].topic].cards.append(make_card(story, sources))
    shown = [topic for topic in topics.values() if topic.cards]

    style = read_template("report.css")
    script = read_template("report.js")
    # autoescape: every value is escaped. Markup() marks our own two files as safe.
    environment = Environment(
        autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True
    )
    return environment.from_string(read_template("report.html")).render(
        policy=make_policy(style, script),
        style=Markup(style),  # noqa: S704  # nosec B704
        script=Markup(script),  # noqa: S704  # nosec B704
        date=format_date(now),
        created=f"{now.astimezone(GEORGIAN_TIME):%H:%M}",
        hours=int(WINDOW.total_seconds() // 3600),
        cards=[card for topic in shown for card in topic.cards],
        topics=shown,
        largest=max((len(topic.cards) for topic in shown), default=1),
        sources=list(sources.values()),
        merged=sum(len(story) - 1 for story in stories),
        ads=numbers.ads,
        unsure=numbers.unsure,
        off_topic=numbers.off_topic,
        cost=numbers.cost,
        tokens=f"{numbers.tokens:,}".replace(",", " "),
    )
