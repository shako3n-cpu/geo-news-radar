"""Lets a person label news items by hand, to measure later how often Claude is right.

The sample has only items that Claude has not analysed yet, so nobody has seen Claude's
topic for them, and it cannot influence the person.
"""

import sqlite3
from pathlib import Path

from pydantic import BaseModel, ValidationError

from radar import db
from radar.config import ConfigError
from radar.models import NewsItem, Topic

SAMPLE_SIZE = 50


class LabelledItem(NewsItem):
    """A news item and the topic that the person chose. None means: not labelled yet."""

    topic: Topic | None = None


class Sample(BaseModel):
    items: list[LabelledItem]


def make_sample(connection: sqlite3.Connection) -> Sample:
    """Choose random items. The news is copied, because the database deletes it after 30 days."""
    news = db.get_random_new_items(connection, SAMPLE_SIZE)
    if len(news) < SAMPLE_SIZE:
        raise ConfigError(
            f"Only {len(news)} items are not analysed yet, but the sample needs {SAMPLE_SIZE}. "
            "Run radar collect first."
        )
    return Sample(items=[LabelledItem(**item.model_dump()) for item in news])


def load_sample(path: Path) -> Sample:
    try:
        return Sample.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, UnicodeDecodeError):
        raise ConfigError(
            f"{path} is damaged. Repair it, or move it away to start again."
        ) from None


def save_sample(path: Path, sample: Sample) -> None:
    """Write a new file first and then swap the two, so that a stop never damages the answers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = path.with_suffix(".tmp")
    new_file.write_text(sample.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    new_file.replace(path)
