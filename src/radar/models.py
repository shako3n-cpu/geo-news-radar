"""Data models. Pydantic checks every value when an object is created."""

from datetime import datetime

from pydantic import BaseModel, Field

MAX_TITLE = 300
MAX_DESCRIPTION = 500
MAX_LINK = 2000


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
