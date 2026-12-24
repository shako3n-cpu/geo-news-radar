"""Data models. Pydantic checks every value when an object is created."""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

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

# "https://...", "www.site" or "site.com/page". A name such as "On.ge" is not a link.
LINK_PATTERN = re.compile(r"://|\bwww\.|\w\.[a-z]{2,}/", re.IGNORECASE)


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
Name = Annotated[str, Field(min_length=1, max_length=MAX_NAME), AfterValidator(check_no_link)]


class Analysis(BaseModel):
    """What Claude says about one news item. A wrong value raises a ValidationError."""

    model_config = ConfigDict(extra="forbid")  # no fields that we did not ask for

    item_id: int
    summary_ka: Annotated[
        str,
        Field(min_length=1, max_length=MAX_SUMMARY),
        AfterValidator(check_no_link),
        AfterValidator(check_georgian),
    ]
    topic: Topic
    organizations: list[Name] = Field(max_length=5)
    places: list[Name] = Field(max_length=5)
    confidence: float = Field(ge=0, le=1)


class Answer(BaseModel):
    """The whole answer of one call."""

    analyses: list[Analysis]
