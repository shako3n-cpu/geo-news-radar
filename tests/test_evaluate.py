"""Tests of "radar eval", with a fake Claude and no costs."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_claude import FakeClaude, make_answer, make_entry, make_item
from typer.testing import CliRunner

from radar import cli, db, evaluate
from radar.label import LabelledItem, Sample, save_json

SAMPLE = Path("evals/sample.json")
PREDICTIONS = Path("evals/predictions.json")
LABELS = ["პოლიტიკა"] * 4 + ["სპორტი"] * 3


def make_sample(labels: list[str | None]) -> None:
    items = [
        LabelledItem.model_validate(make_item(n, title=f"სათაური {n}").model_dump() | {"topic": t})
        for n, t in enumerate(labels, start=1)
    ]
    save_json(SAMPLE, Sample(items=items))


def answer(*topics: str) -> str:
    return make_answer(*[make_entry(n, topic=topic) for n, topic in enumerate(topics, start=1)])


FIRST = answer(*["პოლიტიკა"] * 4, "სპორტი")  # five correct topics
SECOND = answer("სპორტი", "კულტურა")  # one correct, one wrong


def run(monkeypatch: pytest.MonkeyPatch, *answers: str | int) -> FakeClaude:
    fake = FakeClaude(*answers)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "fake")
    monkeypatch.setattr(cli, "new_client", lambda api_key: fake.client)
    return fake


def test_accuracy_is_measured_and_paid_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample([*LABELS])
    fake = run(monkeypatch, FIRST, SECOND)
    result = CliRunner().invoke(cli.app, ["eval"])
    assert result.exit_code == 0
    assert "Topic accuracy: 6 of 7 (86%)" in result.output
    assert "პოლიტიკა: 4 of 4" in result.output and "სპორტი: 2 of 3" in result.output
    assert "სპორტი -> კულტურა | Test: სათაური 7" in result.output
    assert "Cost: $0.0140" in result.output

    assert "6 of 7" in CliRunner().invoke(cli.app, ["eval"]).output
    assert len(fake.requests) == 2


def test_claude_never_sees_the_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample([*LABELS])
    fake = run(monkeypatch, FIRST, SECOND)
    CliRunner().invoke(cli.app, ["eval"])
    for number in range(2):
        for item in fake.sent_items(number):
            assert set(item) == {"item_id", "source", "title", "description"}


def test_claude_is_not_asked_before_all_labels_are_there(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["პოლიტიკა", None])
    fake = run(monkeypatch)
    result = CliRunner().invoke(cli.app, ["eval"])
    assert "1 items have no label yet" in str(result.exception)
    assert fake.requests == []
    SAMPLE.unlink()
    assert "no sample yet" in str(CliRunner().invoke(cli.app, ["eval"]).exception)


def test_answer_with_a_wrong_form_counts_as_a_mistake(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["სპორტი", "პოლიტიკა"])
    bad = make_entry(1, topic="HACKED")
    run(monkeypatch, make_answer(bad, make_entry(2)), make_answer(bad))
    result = CliRunner().invoke(cli.app, ["eval"])
    assert "Topic accuracy: 1 of 2 (50%)" in result.output
    assert "სპორტი -> no answer" in result.output


def test_second_try_can_give_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["პოლიტიკა", "პოლიტიკა"])
    fake = run(monkeypatch, make_answer(make_entry(1)), make_answer(make_entry(2)))
    assert "2 of 2 (100%)" in CliRunner().invoke(cli.app, ["eval"]).output
    assert [item["item_id"] for item in fake.sent_items(1)] == [2]


def test_error_in_the_middle_keeps_the_paid_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample([*LABELS])
    run(monkeypatch, FIRST, 529)
    result = CliRunner().invoke(cli.app, ["eval"])
    assert result.exit_code == 1
    assert "2 items are left" in result.output
    assert "accuracy" not in result.output  # no number from a part of the sample
    fake = run(monkeypatch, SECOND)
    assert "6 of 7" in CliRunner().invoke(cli.app, ["eval"]).output
    assert len(fake.requests) == 1


def test_daily_budget_stops_the_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample([*LABELS])
    monkeypatch.setenv("RADAR_DAILY_BUDGET_USD", "0.01")
    fake = run(monkeypatch)
    result = CliRunner().invoke(cli.app, ["eval"])
    assert result.exit_code == 1
    assert "Stopped by the daily budget" in result.output
    assert fake.requests == []


def test_new_prompt_or_model_is_measured_again(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["პოლიტიკა"])
    run(monkeypatch, answer("პოლიტიკა"))
    CliRunner().invoke(cli.app, ["eval"])
    assert evaluate.load_predictions(PREDICTIONS, "claude-sonnet-5-6").topics
    assert not evaluate.load_predictions(PREDICTIONS, "claude-opus-5-6").topics
    monkeypatch.setattr(evaluate, "SYSTEM_PROMPT", "new prompt")
    assert not evaluate.load_predictions(PREDICTIONS, "claude-sonnet-5-6").topics


def test_dry_run_asks_and_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["პოლიტიკა", None])
    before = SAMPLE.read_bytes()
    fake = run(monkeypatch)
    result = CliRunner().invoke(cli.app, ["eval", "--dry-run"])
    assert result.exit_code == 0
    assert "1 of 2 items still need your label" in result.output
    assert "Would send 2 items" in result.output
    assert fake.requests == []
    assert not PREDICTIONS.exists() and not Path("data/radar.db").exists()
    assert SAMPLE.read_bytes() == before


def test_evaluation_does_not_touch_the_analyses(monkeypatch: pytest.MonkeyPatch) -> None:
    make_sample(["პოლიტიკა"])
    run(monkeypatch, answer("პოლიტიკა"))
    CliRunner().invoke(cli.app, ["eval"])
    connection = db.open_database(Path("data/radar.db"))
    assert connection.execute("SELECT COUNT(*) FROM analyses").fetchone() == (0,)
    assert db.get_spent_today(connection, datetime.now(UTC)) == pytest.approx(0.007)
    assert json.loads(PREDICTIONS.read_text(encoding="utf-8"))["model"] == "claude-sonnet-5-6"
