"""Measures how often Claude chooses the same topic as the person who labelled the sample.

Claude gets the same prompt and the same number of items per call as in "radar analyze".
Its answers are saved after every call, so if the daily budget stops the work, the next
run continues and nothing is paid for twice.
"""

import hashlib
import sqlite3
from itertools import batched
from pathlib import Path

import anthropic
from pydantic import BaseModel, ValidationError

from radar.analyze import BATCH_SIZE, SYSTEM_PROMPT, ask_about_items
from radar.config import ConfigError
from radar.label import LabelledItem, Sample, save_json
from radar.models import NewsItem, Topic


class Predictions(BaseModel):
    """Claude's topics. The keys are links. None means that no answer was correct in form."""

    model: str
    prompt: str  # the fingerprint of the prompt that gave these answers
    topics: dict[str, Topic | None] = {}


def load_predictions(path: Path, model: str) -> Predictions:
    """Return the saved answers. After a change of the model or the prompt, start again."""
    empty = Predictions(model=model, prompt=hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest())
    if not path.exists():
        return empty
    try:
        saved = Predictions.model_validate_json(path.read_text(encoding="utf-8"))
    except (ValidationError, UnicodeDecodeError):
        raise ConfigError(f"{path} is damaged. Move it away to start again.") from None
    return saved if (saved.model, saved.prompt) == (empty.model, empty.prompt) else empty


def get_missing(sample: Sample, predictions: Predictions) -> list[LabelledItem]:
    return [item for item in sample.items if item.link not in predictions.topics]


def ask_for_predictions(
    client: anthropic.Anthropic,
    connection: sqlite3.Connection,
    sample: Sample,
    predictions: Predictions,
    path: Path,
    daily_budget: float,
) -> None:
    """Ask Claude about the items that have no answer yet."""
    model = predictions.model
    for batch in batched(get_missing(sample, predictions), BATCH_SIZE):
        # Only the news goes to Claude, never the topic that the person chose.
        items = {
            number: NewsItem(**item.model_dump(exclude={"topic"}))
            for number, item in enumerate(batch, start=1)
        }
        good = ask_about_items(client, connection, items, model, daily_budget)
        for number, analysis in good.items():
            predictions.topics[items[number].link] = analysis.topic
        save_json(path, predictions)

        for number, item in items.items():
            if number not in good:  # one more try, alone, as in "radar analyze"
                second = ask_about_items(client, connection, {number: item}, model, daily_budget)
                predictions.topics[item.link] = second[number].topic if number in second else None
                save_json(path, predictions)


def describe_result(sample: Sample, predictions: Predictions) -> str:
    """Compare both sets of topics and write the result as text."""
    total: dict[str, int] = {}
    right: dict[str, int] = {}
    mistakes = []
    for item in sample.items:
        person = str(item.topic)
        claude = predictions.topics[item.link]
        total[person] = total.get(person, 0) + 1
        if claude == item.topic:
            right[person] = right.get(person, 0) + 1
        else:
            mistakes.append(f"  {person} -> {claude or 'no answer'} | {item.source}: {item.title}")

    correct = sum(right.values())
    count = len(sample.items)
    lines = [f"Topic accuracy: {correct} of {count} ({100 * correct / count:.0f}%)", ""]
    lines.append("By the topic that you chose:")
    lines += [f"  {topic}: {right.get(topic, 0)} of {number}" for topic, number in total.items()]
    if mistakes:
        lines += ["", "Different answers (yours -> Claude's):", *mistakes]
    return "\n".join(lines)
