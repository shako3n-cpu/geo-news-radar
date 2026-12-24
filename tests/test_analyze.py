import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from fake_claude import FakeClaude, make_answer, make_entry, make_item
from typer.testing import CliRunner

from radar import cli, db
from radar.analyze import SYSTEM_PROMPT, analyze_batch, new_client, read_answer

FILE = Path("data/radar.db")
MODEL = "claude-sonnet-5-6"


def database_with_items(count: int) -> sqlite3.Connection:
    connection = db.open_database(FILE)
    items = [make_item(number) for number in range(1, count + 1)]
    now = datetime.now(UTC)
    db.save_items(connection, "https://news.example/feed", items, "", "", now)
    return connection


def run_batch(fake: FakeClaude, connection: sqlite3.Connection) -> tuple[int, int]:
    items = db.get_new_items(connection, 10)
    return analyze_batch(fake.client, connection, items, MODEL, 0.50)


def statuses(connection: sqlite3.Connection) -> dict[int, str]:
    return dict(connection.execute("SELECT item_id, status FROM analyses").fetchall())


# One call for several items


def test_items_of_a_batch_are_sent_together_and_saved() -> None:
    connection = database_with_items(3)
    fake = FakeClaude(make_answer(make_entry(1), make_entry(2), make_entry(3)))
    assert run_batch(fake, connection) == (3, 0)
    assert len(fake.requests) == 1
    assert [item["item_id"] for item in fake.sent_items()] == [3, 2, 1]
    row = connection.execute(
        "SELECT status, summary_ka, topic, organizations, places, confidence, is_ad "
        "FROM analyses WHERE item_id = 1"
    ).fetchone()
    summary = "მთავრობამ ახალი პროგრამა წარადგინა."
    assert row == ("done", summary, "პოლიტიკა", '["მთავრობა"]', '["თბილისი"]', 0.9, 0)


def test_request_has_a_schema_and_no_tools() -> None:
    connection = database_with_items(1)
    fake = FakeClaude(make_answer(make_entry(1)))
    run_batch(fake, connection)
    request = fake.requests[0]
    assert "tools" not in request
    assert request["model"] == MODEL
    assert request["output_config"]["format"]["type"] == "json_schema"


# Wrong answers


@pytest.mark.parametrize(
    "changes",
    [
        {"summary_ka": ""},
        {"summary_ka": "ა" * 301},
        {"topic": "ამინდი"},
        {"organizations": ["ა"] * 6},
        {"places": ["ა" * 101]},
        {"confidence": 1.5},
        {"confidence": None},
        {"is_ad": None},
        {"is_ad": "yes"},
        {"is_ad": 1},
        {"extra": "field"},
    ],
)
def test_wrong_values_are_not_accepted(changes: dict[str, Any]) -> None:
    items = {1: make_item(1), 2: make_item(2)}
    answer = make_answer(make_entry(1, **changes), make_entry(2))
    assert list(read_answer(answer, items)) == [2]  # the other item is not harmed


def test_missing_is_ad_is_not_accepted() -> None:
    entry = make_entry(1)
    del entry["is_ad"]
    assert read_answer(make_answer(entry), {1: make_item(1)}) == {}


# The old prompt gave summaries like the first four. The news in them is invented.
@pytest.mark.parametrize(
    "summary",
    [
        "სათაურის მიხედვით, მსახიობი კინოდან თეატრში გადადის.",
        "ველოსიპედის რეკლამაში ძაღლი ჩანს. აღწერაში ასევე ნახსენებია მაღაზიის გახსნა.",
        "მასალა ეხება ბავშვების საყვარელ წიგნებს.",
        "მასალა განიხილავს, რატომ გახდა ველოსიპედი პოპულარული.",
        "სტატიის თანახმად, ფასები გაიზარდა.",
    ],
)
def test_summary_about_the_text_is_not_accepted(summary: str) -> None:
    answer = make_answer(make_entry(1, summary_ka=summary))
    assert read_answer(answer, {1: make_item(1)}) == {}


@pytest.mark.parametrize(
    "summary",
    [
        "სათაური მეოთხედ მოიგო „დინამომ“.",
        "ახალი კანონის ტექსტის მიხედვით, გადასახადი შემცირდება.",
        "მთავრობის განცხადების თანახმად, ფასები გაიზარდა.",
        "სტატისტიკის მიხედვით, მოსახლეობა გაიზარდა.",
    ],
)
def test_news_with_similar_words_is_accepted(summary: str) -> None:
    answer = make_answer(make_entry(1, summary_ka=summary))
    assert list(read_answer(answer, {1: make_item(1)})) == [1]


def test_prompt_explains_ads_and_direct_summaries() -> None:
    assert "not sure, answer false" in SYSTEM_PROMPT
    assert 'no "სათაურის მიხედვით"' in SYSTEM_PROMPT
    assert "If the description is empty, write one short sentence" in SYSTEM_PROMPT


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "{}", '{"analyses": 5}'])
def test_answer_that_is_not_our_json_gives_nothing(text: str) -> None:
    assert read_answer(text, {1: make_item(1)}) == {}


def test_only_the_bad_item_is_tried_again_alone() -> None:
    connection = database_with_items(2)
    fake = FakeClaude(
        make_answer(make_entry(1), make_entry(2, topic="ამინდი")), make_answer(make_entry(2))
    )
    assert run_batch(fake, connection) == (2, 0)
    assert [item["item_id"] for item in fake.sent_items(1)] == [2]
    assert statuses(connection) == {1: "done", 2: "done"}


def test_second_wrong_answer_marks_the_item_as_failed() -> None:
    connection = database_with_items(1)
    fake = FakeClaude("not json", "still not json")
    assert run_batch(fake, connection) == (0, 1)
    assert statuses(connection) == {1: "failed"}
    assert connection.execute("SELECT summary_ka FROM analyses").fetchone() == (None,)
    assert db.get_new_items(connection, 10) == {}  # it is not sent a third time


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_answer_that_stopped_early_is_not_used(reason: str) -> None:
    connection = database_with_items(1)
    good = make_answer(make_entry(1))
    fake = FakeClaude(good, good, stop_reason=reason)
    assert run_batch(fake, connection) == (0, 1)
    # Both calls are paid, so both are counted.
    assert db.get_spent_today(connection, datetime.now(UTC)) == pytest.approx(0.014)


def test_item_from_an_older_version_is_analysed_once_more() -> None:
    connection = database_with_items(2)
    run_batch(FakeClaude(make_answer(make_entry(1), make_entry(2))), connection)
    db.save_failure(connection, 2, datetime.now(UTC))
    # This is how the table looked before the "is_ad" column.
    connection.execute("ALTER TABLE analyses DROP COLUMN is_ad")
    connection.close()

    connection = db.open_database(FILE)
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    assert db.get_analyzed_items(connection, long_ago) == {}  # it waits for the new analysis
    assert list(db.get_new_items(connection, 10)) == [1]  # the failed item is not tried again
    fake = FakeClaude(make_answer(make_entry(1, summary_ka="ახალი ტექსტი.", is_ad=True)))
    assert run_batch(fake, connection) == (1, 0)
    item = db.get_analyzed_items(connection, long_ago)[1]
    assert (item.summary_ka, item.is_ad) == ("ახალი ტექსტი.", True)
    assert db.get_new_items(connection, 10) == {}


# Money


def test_tokens_and_cost_are_saved() -> None:
    connection = database_with_items(1)
    run_batch(FakeClaude(make_answer(make_entry(1))), connection)
    row = connection.execute("SELECT model, input_tokens, output_tokens, cost_usd FROM api_calls")
    assert row.fetchone() == (MODEL, 1000, 500, pytest.approx(0.007))


def test_error_status_costs_nothing_but_a_timeout_counts_in_full() -> None:
    connection = database_with_items(1)
    now = datetime.now(UTC)
    with pytest.raises(anthropic.APIStatusError):
        run_batch(FakeClaude(529), connection)
    assert db.get_spent_today(connection, now) == 0

    # After a timeout nobody knows if the call was billed: 1000 input + 6000 output tokens.
    with pytest.raises(anthropic.APITimeoutError):
        run_batch(FakeClaude(httpx2.ReadTimeout("slow")), connection)
    assert db.get_spent_today(connection, now) == pytest.approx(0.062)
    assert statuses(connection) == {}  # the item waits for the next run


def test_key_goes_only_to_the_real_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.example")
    client = new_client("fake")
    assert client.base_url.host == "api.anthropic.com"
    assert client.max_retries == 0


# The whole "radar analyze" command


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "fake")


@pytest.mark.usefixtures("key")
def test_command_sends_each_item_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    database_with_items(7).close()
    fake = FakeClaude(
        make_answer(*[make_entry(number) for number in (7, 6, 5, 4, 3)]),
        make_answer(make_entry(2), make_entry(1)),
    )
    monkeypatch.setattr(cli, "new_client", lambda api_key: fake.client)
    result = CliRunner().invoke(cli.app, ["analyze"])
    assert result.exit_code == 0
    assert "7 analysed, 0 failed, 0 still waiting" in result.output
    assert "Cost: $0.0140" in result.output

    result = CliRunner().invoke(cli.app, ["analyze"])
    assert "No new items" in result.output
    assert len(fake.requests) == 2


@pytest.mark.usefixtures("key")
def test_command_respects_the_item_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    database_with_items(3).close()
    monkeypatch.setenv("RADAR_MAX_ITEMS_PER_RUN", "1")
    fake = FakeClaude(make_answer(make_entry(3)))
    monkeypatch.setattr(cli, "new_client", lambda api_key: fake.client)
    result = CliRunner().invoke(cli.app, ["analyze"])
    assert "1 analysed, 0 failed, 2 still waiting" in result.output


@pytest.mark.usefixtures("key")
def test_command_stops_at_the_daily_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    database_with_items(7).close()
    monkeypatch.setenv("RADAR_DAILY_BUDGET_USD", "0.065")  # enough for one call only
    fake = FakeClaude(make_answer(*[make_entry(number) for number in (7, 6, 5, 4, 3)]))
    monkeypatch.setattr(cli, "new_client", lambda api_key: fake.client)
    result = CliRunner().invoke(cli.app, ["analyze"])
    assert result.exit_code == 0
    assert "Stopped by the daily budget" in result.output
    assert "5 analysed, 0 failed, 2 still waiting" in result.output
    assert len(fake.requests) == 1


@pytest.mark.usefixtures("key")
def test_command_reports_an_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    database_with_items(1).close()
    monkeypatch.setattr(cli, "new_client", lambda api_key: FakeClaude(401).client)
    result = CliRunner().invoke(cli.app, ["analyze"])
    assert result.exit_code == 1
    assert "0 analysed, 0 failed, 1 still waiting" in result.output


def test_command_needs_a_key() -> None:
    database_with_items(1).close()
    result = CliRunner().invoke(cli.app, ["analyze"])
    assert "RADAR_ANTHROPIC_API_KEY is missing" in str(result.exception)


def test_dry_run_needs_no_key_and_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_client(api_key: str) -> None:
        raise AssertionError("dry run must not call Claude")

    database_with_items(2).close()
    before = FILE.read_bytes()
    monkeypatch.setattr(cli, "new_client", no_client)
    result = CliRunner().invoke(cli.app, ["analyze", "--dry-run"])
    assert result.exit_code == 0
    assert "Would send 2 items" in result.output
    assert FILE.read_bytes() == before


def test_schema_lists_every_topic() -> None:
    connection = database_with_items(1)
    fake = FakeClaude(make_answer(make_entry(1)))
    run_batch(fake, connection)
    schema = json.dumps(fake.requests[0]["output_config"], ensure_ascii=False)
    for topic in ("პოლიტიკა", "ეკონომიკა", "ტექნოლოგია", "საზოგადოება", "სპორტი", "კულტურა"):
        assert topic in schema
