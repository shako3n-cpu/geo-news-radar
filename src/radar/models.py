"""Data models. Pydantic checks every value when an object is created."""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from radar.clean import make_one_line

MAX_TITLE = 300
MAX_DESCRIPTION = 500
MAX_LINK = 2000
MAX_SUMMARY = 300
MAX_NAME = 100

Topic = Literal[
    "პოლიტიკა",
    "ეკონომიკა",
    "ტექნოლოგია",
    "საზოგადოება",
    "სპორტი",
    "კულტურა",
    "მსოფლიო",
    "სხვა",
]

# "https://...", "www.site", "site.com/page" or "1.2.3.4/page". A name such as "On.ge" is not
# a link. The letters after the dot can be from any alphabet.
LINK_PATTERN = re.compile(
    r"://|\bwww\.|\S\.[^\W\d_]{2,}(?:[/?#]|:\d)|\d(?:\.\d{1,3}){3}[/?#:]", re.IGNORECASE
)

# Summaries that talk about the text ("according to the title") and not about the news.
# "(?!სტ)": "სტატია" is an article, but "სტატისტიკა" (statistics) is normal news.
ABOUT_THE_TEXT = re.compile(
    r"(?:^|[.!?]\s+)(?:სათაურ|აღწერ|მასალ|სტატი(?!სტ)|ტექსტ)\w*\s+(?:ასევე\s+)?"
    r"(?:მიხედვით|თანახმად|ნახსენებ|ნათქვამ|აღნიშნ|ეხება|განიხილავ)"
)


def check_not_empty(text: str) -> str:
    if not text:
        raise ValueError("the text is empty")
    return text


def check_no_link(text: str) -> str:
    """Links come only from our database, never from the model."""
    if LINK_PATTERN.search(text):
        raise ValueError("links are not allowed")
    return text


def check_georgian(text: str) -> str:
    """At least half of the letters must be Georgian. Foreign names can stay in Latin."""
    letters = [c for c in text if c.isalpha()]
    georgian = [c for c in letters if "ა" <= c <= "ჰ"]
    if not georgian or len(georgian) * 2 < len(letters):
        raise ValueError("the text is not in Georgian")
    return text


def check_tells_the_news(text: str) -> str:
    """No sentence may start with words such as "სათაურის მიხედვით"."""
    if ABOUT_THE_TEXT.search(text):
        raise ValueError("the summary describes the text, not the news")
    return text


class Source(BaseModel):
    """One news site from sources.toml."""

    name: str = Field(min_length=1, max_length=50)
    url: str
    domains: list[str] = Field(min_length=1)


class NewsItem(BaseModel):
    """One news item. There is no field for the full article, because we never store it."""

    source: str
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    link: str = Field(max_length=MAX_LINK)
    published_at: datetime
    description: str = Field(max_length=MAX_DESCRIPTION)


# The name of an organisation or a place.
Name = Annotated[
    str,
    Field(max_length=MAX_NAME),
    AfterValidator(make_one_line),
    AfterValidator(check_not_empty),
    AfterValidator(check_no_link),
]


class Analysis(BaseModel):
    """What Claude says about one news item. A wrong value raises a ValidationError."""

    model_config = ConfigDict(extra="forbid")  # no fields that we did not ask for

    item_id: int
    summary_ka: Annotated[
        str,
        Field(min_length=1, max_length=MAX_SUMMARY),
        AfterValidator(make_one_line),  # first, so that nothing can hide from the next checks
        AfterValidator(check_no_link),
        AfterValidator(check_georgian),
        AfterValidator(check_tells_the_news),
    ]
    topic: Topic
    is_ad: bool = Field(strict=True)  # strict: "yes" or 1 is not True
    organizations: list[Name] = Field(max_length=5)
    places: list[Name] = Field(max_length=5)
    confidence: float = Field(ge=0, le=1)


class Answer(BaseModel):
    """The whole answer of one call."""

    analyses: list[Analysis]


class AnalyzedItem(NewsItem):
    """A news item together with the parts of its analysis that the digest needs."""

    summary_ka: str
    topic: Topic
    is_ad: bool
    confidence: float


class PairDecision(BaseModel):
    """What Claude says about two items: are they the same story?"""

    model_config = ConfigDict(extra="forbid", strict=True)  # strict: "yes" is not True

    pair_id: int
    same_story: bool


class PairAnswer(BaseModel):
    """The whole answer of one call about duplicates."""

    model_config = ConfigDict(extra="forbid")

    pairs: list[PairDecision]
