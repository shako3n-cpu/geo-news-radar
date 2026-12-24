"""Tests of the whole "radar digest" command, with a fake Telegram and a fake Claude."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_claude import FakeClaude, make_entry
from typer.testing import CliRunner

from radar import cli, db, notify
from radar.models import Analysis, NewsItem
from radar.notify import NotSentError, UnknownDeliveryError

FILE = Path("data/radar.db")
APPLES = "ქალაქის ბაღში ვაშლის ხეები აყვავდა"
STUDENTS = "წიგნის მაღაზიის საზაფხულო ფასდაკლება სტუდენტებისთვის"
PUPILS = "წიგნის მაღაზიის საზაფხულო ფასდაკლება მოსწავლეებისთვის"
SUMMARIES = ["ერთი ორი სამი", "ვაშლი მსხალი ატამი", "მთა ზღვა ტბა", "წითელი თეთრი შავი"]


def add_items(
    *titles: str,
    confidence: float = 0.9,
    hours_ago: int = 1,
    is_ad: bool = False,
    topic: str = "პოლიტიკა",
) -> None:
    """Store analysed items. Every item is from another source."""
    connection = db.open_database(FILE)
    now = datetime.now(UTC)
    first = connection.execute("SELECT COUNT(*) FROM items").fetchone()[0] + 1
    for number, title in enumerate(titles, start=first):
        item = NewsItem(
            source=f"Site{number}",
            title=title,
            link=f"https://news.example/{number}",
            published_at=now - timedelta(hours=hours_ago),
            description="",
        )
        db.save_items(connection, "https://news.example/feed", [item], "", "", now)
        summary = SUMMARIES[len(title) % len(SUMMARIES)]  # the same title has the same summary
        entry = make_entry(
            number, summary_ka=summary, confidence=confidence, is_ad=is_ad, topic=topic
        )
        db.save_analysis(connection, Analysis.model_validate(entry), now)
    connection.close()


def sent_ids() -> set[int]:
    return db.get_sent_ids(sqlite3.connect(FILE))


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The messages that arrive in the fake chat."""
    messages: list[str] = []
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "fake")
    monkeypatch.setenv("RADAR_TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("RADAR_TELEGRAM_CHAT_ID", "987")
    monkeypatch.setattr(notify, "send_message", lambda token, chat_id, text: messages.append(text))
    monkeypatch.setattr("radar.cli.time.sleep", lambda seconds: None)
    return messages


def run(monkeypatch: pytest.MonkeyPatch, *answers: str | int) -> FakeClaude:
    fake = FakeClaude(*answers)
    monkeypatch.setattr(cli, "new_client", lambda api_key: fake.client)
    return fake


def pair_answer(same: bool) -> str:
    return json.dumps({"pairs": [{"pair_id": 1, "same_story": same}]})


def test_second_run_sends_nothing(chat: list[str]) -> None:
    add_items(APPLES, APPLES)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert result.exit_code == 0
    assert "Sent 1 stories in 1 messages, 1 duplicates merged" in result.output
    assert "Site1</a> · <a" in chat[0]
    assert "1 სიახლე · 2 წყარო · 1 დუბლიკატი გაერთიანდა" in chat[0]
    assert sent_ids() == {1, 2}

    result = CliRunner().invoke(cli.app, ["digest"])
    assert "No new stories to send" in result.output
    assert len(chat) == 1


def test_later_copy_of_a_sent_story_is_not_sent(chat: list[str]) -> None:
    add_items(APPLES)
    CliRunner().invoke(cli.app, ["digest"])
    add_items(APPLES)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "No new stories to send" in result.output
    assert len(chat) == 1


def test_copy_of_a_story_sent_days_ago_is_not_sent(chat: list[str]) -> None:
    # The sent item is older than 48 hours, but its copy was published within 48 hours of it.
    add_items(APPLES, hours_ago=60)
    connection = db.open_database(FILE)
    db.save_sent(connection, [1], datetime.now(UTC))
    connection.close()
    add_items(APPLES, hours_ago=20)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "No new stories to send" in result.output
    assert chat == []


@pytest.mark.parametrize(("same", "stories"), [(True, 1), (False, 2)])
def test_claude_decides_the_unsure_pair_and_is_paid_once(
    same: bool, stories: int, chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(STUDENTS, PUPILS)
    fake = run(monkeypatch, pair_answer(same))
    result = CliRunner().invoke(cli.app, ["digest"])
    assert f"Sent {stories} stories" in result.output
    assert "Asked about 1 possible duplicates. Cost: $0.0070" in result.output
    CliRunner().invoke(cli.app, ["digest"])
    assert len(fake.requests) == 1


def test_digest_is_sent_even_if_claude_is_down(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(STUDENTS, PUPILS)
    run(monkeypatch, 529)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert result.exit_code == 0
    assert "may repeat a story" in result.output
    assert "Sent 2 stories" in result.output


def test_digest_is_sent_even_if_the_budget_is_used_up(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(STUDENTS, PUPILS)
    monkeypatch.setenv("RADAR_DAILY_BUDGET_USD", "0.01")
    fake = run(monkeypatch)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Stopped by the daily budget" in result.output
    assert "Sent 2 stories" in result.output
    assert fake.requests == []


def test_news_with_low_confidence_is_not_sent(chat: list[str]) -> None:
    add_items(APPLES, confidence=0.3)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Left out 1 items" in result.output
    assert chat == []


def test_only_unsure_news_of_the_last_48_hours_is_counted(chat: list[str]) -> None:
    add_items(APPLES, confidence=0.4)
    add_items(STUDENTS, confidence=0.4, hours_ago=60)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Left out 1 items that Claude was not sure of" in result.output


def test_ads_are_counted_but_not_sent(chat: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    fake = run(monkeypatch)
    add_items(STUDENTS, PUPILS, is_ad=True)
    add_items(PUPILS, is_ad=True, hours_ago=60)  # too old for this digest, so not counted
    add_items(APPLES)
    dry = CliRunner().invoke(cli.app, ["digest", "--dry-run"])
    assert "Would send 1 stories" in dry.output
    assert dry.output.endswith("Left out 2 ads from the last 48 hours\n")

    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Sent 1 stories" in result.output
    assert result.output.endswith("Left out 2 ads from the last 48 hours\n")
    assert "Site4" in chat[0] and "Site1" not in chat[0]
    assert "2 რეკლამა გამოტოვდა" in chat[0]
    assert fake.requests == []  # no money is spent on comparing ads
    count = sqlite3.connect(FILE).execute("SELECT COUNT(*) FROM analyses WHERE is_ad = 1")
    assert count.fetchone() == (3,)  # the ads stay in the database

    result = CliRunner().invoke(cli.app, ["digest"])
    assert result.output.endswith("No new stories to send\nLeft out 2 ads from the last 48 hours\n")


def test_topic_filter_leaves_items_out_and_counts_them(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RADAR_TOPICS", "sport,culture")
    fake = run(monkeypatch)
    add_items(STUDENTS, PUPILS)  # politics
    add_items(APPLES, topic="სპორტი")
    add_items("სხვა ამბავი", hours_ago=60)  # too old for this digest, so not counted
    add_items("რეკლამა", is_ad=True)  # counted as an ad
    add_items("უცნობი", confidence=0.3)  # counted as unsure
    dry = CliRunner().invoke(cli.app, ["digest", "--dry-run"])
    assert "Would send 1 stories" in dry.output

    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Topic filter left out 2 items from the last 48 hours" in result.output
    assert "Left out 1 items that Claude was not sure of" in result.output
    assert "Left out 1 ads" in result.output
    assert "Sent 1 stories" in result.output
    assert "სპორტი" in chat[0] and "პოლიტიკა" not in chat[0]
    assert "2 გამოტოვა თემების ფილტრმა" in chat[0]
    assert fake.requests == []  # no money is spent on comparing items that are not shown
    count = sqlite3.connect(FILE).execute("SELECT COUNT(*) FROM analyses")
    assert count.fetchone() == (6,)  # everything stays in the database
    assert sent_ids() == {3}  # so the others can still be sent after a change of the filter


def test_without_a_filter_nothing_is_said_about_it(chat: list[str]) -> None:
    add_items(APPLES)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "Topic filter" not in result.output
    assert "ფილტრმა" not in chat[0]


def test_rejected_message_can_be_sent_again(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(APPLES)

    def reject(token: str, chat_id: str, text: str) -> None:
        raise NotSentError("400 chat not found")

    with monkeypatch.context() as patch:
        patch.setattr(notify, "send_message", reject)
        assert CliRunner().invoke(cli.app, ["digest"]).exit_code == 1
    assert sent_ids() == set()
    assert "Sent 1 stories" in CliRunner().invoke(cli.app, ["digest"]).output


def test_message_with_unknown_delivery_is_not_sent_again(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(APPLES)

    def lose_connection(token: str, chat_id: str, text: str) -> None:
        assert sent_ids() == {1}  # marked before sending, in case the program stops here
        raise UnknownDeliveryError("ReadTimeout")

    with monkeypatch.context() as patch:
        patch.setattr(notify, "send_message", lose_connection)
        assert CliRunner().invoke(cli.app, ["digest"]).exit_code == 1
    assert "No new stories" in CliRunner().invoke(cli.app, ["digest"]).output
    assert chat == []


def test_error_in_the_second_message_keeps_the_first(
    chat: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_items(*[f"სათაური{n} ამბავი{n}" for n in range(1, 5)])
    messages = [notify.Message("one", [1, 2]), notify.Message("two", [3, 4])]
    monkeypatch.setattr(notify, "build_messages", lambda *args: messages)
    run(monkeypatch, 529)

    def send(token: str, chat_id: str, text: str) -> None:
        if text == "two":
            raise NotSentError("busy")

    monkeypatch.setattr(notify, "send_message", send)
    assert CliRunner().invoke(cli.app, ["digest"]).exit_code == 1
    assert sent_ids() == {1, 2}


def test_dry_run_sends_nothing_pays_nothing_and_needs_no_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("dry run must not do this")

    add_items(STUDENTS, PUPILS)
    before = FILE.read_bytes()
    monkeypatch.setattr(cli, "new_client", forbidden)
    monkeypatch.setattr(notify, "send_message", forbidden)
    result = CliRunner().invoke(cli.app, ["digest", "--dry-run"])
    assert result.exit_code == 0
    assert "Would ask Claude about 1 possible duplicates" in result.output
    assert "Would send 2 stories" in result.output
    assert SUMMARIES[1] in result.output
    assert FILE.read_bytes() == before


def test_telegram_settings_are_checked_before_claude_is_paid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_items(STUDENTS, PUPILS)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "fake")
    fake = run(monkeypatch)
    result = CliRunner().invoke(cli.app, ["digest"])
    assert "RADAR_TELEGRAM_BOT_TOKEN is missing" in str(result.exception)
    assert fake.requests == []


def test_deleted_items_take_their_marks_along() -> None:
    add_items(APPLES, APPLES)
    connection = db.open_database(FILE)
    now = datetime.now(UTC)
    db.save_sent(connection, [1], now)
    db.save_pair_answers(connection, {(1, 2): True}, now)
    db.delete_old_items(connection, now + timedelta(days=31))
    assert db.get_sent_ids(connection) == set()
    assert db.get_pair_answers(connection) == {}


def test_two_programs_cannot_send_the_same_item() -> None:
    add_items(APPLES)
    connection = db.open_database(FILE)
    db.save_sent(connection, [1], datetime.now(UTC))
    with pytest.raises(sqlite3.IntegrityError):
        db.save_sent(connection, [1], datetime.now(UTC))
