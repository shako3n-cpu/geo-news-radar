"""Tests of "radar label": the person answers in a fake terminal."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fake_claude import make_entry, make_item
from typer.testing import CliRunner, Result

from radar import cli, db, label
from radar.models import Analysis

FILE = Path("evals/sample.json")


@pytest.fixture(autouse=True)
def three_items(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three new items, and one that Claude has already analysed."""
    monkeypatch.setattr(label, "SAMPLE_SIZE", 3)
    connection = db.open_database(Path("data/radar.db"))
    now = datetime.now(UTC)
    items = [make_item(n, title=f"სათაური {n}", description="საიდუმლო აღწერა") for n in range(1, 5)]
    items = [item.model_copy(update={"published_at": now}) for item in items]
    db.save_items(connection, "https://news.example/feed", items, "", "", now)
    db.save_analysis(connection, Analysis.model_validate(make_entry(4)), now)
    connection.close()


def run(answers: str, *options: str) -> Result:
    return CliRunner().invoke(cli.app, ["label", *options], input=answers)


def saved() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = json.loads(FILE.read_text(encoding="utf-8"))["items"]
    return items


def topics() -> list[str | None]:
    return [item["topic"] for item in saved()]


def test_person_can_stop_and_continue() -> None:
    result = run("1\nq\n")
    assert result.exit_code == 0
    assert "0 of 3 items are labelled" in result.output
    assert topics() == ["პოლიტიკა", None, None]
    first_sample = [item["title"] for item in saved()]

    result = run("5\n8\n")
    assert "1 of 3 items are labelled" in result.output
    assert "[2/3]" in result.output and "[1/3]" not in result.output
    assert "All items are labelled" in result.output
    assert topics() == ["პოლიტიკა", "სპორტი", "სხვა"]
    assert [item["title"] for item in saved()] == first_sample  # the sample never changes


def test_every_answer_is_saved_at_once() -> None:
    result = run("2\n")  # the terminal closes before the second answer
    assert result.exit_code != 0
    assert topics() == ["ეკონომიკა", None, None]


def test_wrong_input_is_asked_again() -> None:
    result = run("0\n9\n-1\n1.5\nabc\n²\n3\nq\n")
    assert result.output.count("Please type a number from 1 to 8") == 6
    assert topics() == ["ტექნოლოგია", None, None]


def test_back_corrects_the_last_answer() -> None:
    run("b\n1\n2\nb\n3\nq\n")
    assert topics() == ["პოლიტიკა", "ტექნოლოგია", None]


def test_only_title_source_and_topics_are_shown() -> None:
    result = run("q\n")
    assert "[1/3] Test\nსათაური" in result.output
    assert "1  პოლიტიკა" in result.output and "8  სხვა" in result.output
    assert "საიდუმლო" not in result.output


def test_sample_has_only_items_that_claude_has_not_seen() -> None:
    run("q\n")
    assert sorted(item["title"] for item in saved()) == ["სათაური 1", "სათაური 2", "სათაური 3"]


def test_dry_run_saves_nothing() -> None:
    result = run("", "--dry-run")
    assert "Would save 3 random items" in result.output
    assert not FILE.exists()
    run("1\nq\n")
    before = FILE.read_bytes()
    assert "1 of 3 items are labelled" in run("", "--dry-run").output
    assert FILE.read_bytes() == before


def test_too_few_items_and_damaged_file_give_clear_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(label, "SAMPLE_SIZE", 50)
    assert "Only 3 items are not analysed" in str(run("").exception)
    FILE.parent.mkdir()
    FILE.write_text("{broken", encoding="utf-8")
    assert "is damaged" in str(run("").exception)
    assert FILE.read_text(encoding="utf-8") == "{broken"  # the answers may still be saved by hand
