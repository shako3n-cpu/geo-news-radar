import json
from datetime import UTC, datetime
from typing import get_args

import httpx
import pytest

from radar import notify
from radar.models import AnalyzedItem, Topic
from radar.notify import (
    MAX_MESSAGE,
    NotSentError,
    UnknownDeliveryError,
    build_messages,
    format_story,
    get_length,
    send_message,
    to_plain,
)
from radar.words import TOPIC_EMOJI

NOW = datetime(2026, 12, 24, 21, 0, tzinfo=UTC)  # already 25 December in Georgia
TOKEN = "123456789" + ":" + "Ab3_" * 9


def make(number: int = 1, **changes: object) -> AnalyzedItem:
    values: dict[str, object] = {
        "source": "One",
        "title": "სათაური",
        "link": f"https://news.example/{number}",
        "published_at": NOW,
        "description": "",
        "summary_ka": f"ამბავი ნომერი {number}.",
        "topic": "პოლიტიკა",
        "is_ad": False,
        "confidence": 0.9,
    }
    return AnalyzedItem.model_validate(values | changes)


# --- The text ---


def test_story_has_a_summary_and_a_link_to_every_source() -> None:
    story = [make(1), make(2, source="Two"), make(3, source="One")]
    assert format_story(story) == (
        "• ამბავი ნომერი 1.\n"
        '<a href="https://news.example/1">One</a> · <a href="https://news.example/2">Two</a>\n\n'
    )


def test_all_text_is_escaped() -> None:
    story = make(
        source="A & <b>B</b>",
        summary_ka='<a href="https://evil.example">დააჭირე</a> & "ნახე"',
        link='https://news.example/?a=1&b="><b>',
    )
    text = format_story([story])
    assert text.count("<") == 2  # only our own <a ...> and </a>
    assert "&lt;a href=" in text
    assert "A &amp; &lt;b&gt;B&lt;/b&gt;" in text
    assert 'href="https://news.example/?a=1&amp;b=&quot;&gt;&lt;b&gt;"' in text


def test_summary_cannot_create_links_or_new_lines() -> None:
    text = format_story([make(summary_ka="ნახე evil.ge ან @evil,\n\nფასი 19.7 ლარი.")])
    assert "evil.\u2060ge" in text
    assert "@\u2060evil" in text
    assert "evil❤.\u2060ws" in format_story([make(summary_ka="ნახე evil❤.ws")])
    assert "19.7 ლარი.\n" in text  # numbers do not change
    assert "93.\u2060184.215.14" in format_story([make(summary_ka="ნახე 93.184.215.14")])
    assert text.count("\n") == 3  # after the summary, and two at the end


def test_messages_are_sorted_by_topic_and_dated_in_georgian_time() -> None:
    items = {1: make(1, topic="სპორტი"), 2: make(2), 3: make(3, topic="სპორტი")}
    messages = build_messages(items, [[1], [2], [3]], 0, 0, NOW)
    assert len(messages) == 1
    assert to_plain(messages[0].text).splitlines() == [
        "📡 Geo News Radar",
        "პარასკევი, 25 დეკემბერი, 2026",
        "3 სიახლე · 1 წყარო · 0 დუბლიკატი გაერთიანდა · 0 რეკლამა გამოტოვდა",
        "",
        "🏛️ პოლიტიკა",
        "",
        "• ამბავი ნომერი 2.",
        "One",
        "",
        "⚽ სპორტი",
        "",
        "• ამბავი ნომერი 1.",
        "One",
        "",
        "• ამბავი ნომერი 3.",
        "One",
    ]
    assert messages[0].item_ids == [2, 1, 3]


def test_long_digest_is_split_and_nothing_is_lost() -> None:
    items = {n: make(n, summary_ka="ა😀" * 150) for n in range(1, 41)}
    messages = build_messages(items, [[n] for n in items], 0, 0, NOW)
    assert len(messages) > 1
    for message in messages:
        assert get_length(message.text) <= MAX_MESSAGE
        assert "<b>პოლიტიკა</b>" in message.text
        assert message.text.count("<a ") == message.text.count("</a>") == len(message.item_ids)
    assert [item_id for message in messages for item_id in message.item_ids] == list(items)
    # Every story is whole, and all of it is in one message.
    for number, item in items.items():
        story = format_story([item])
        assert [story in message.text for message in messages].count(True) == 1, number
    assert messages[0].text.startswith("📡") and "📡" not in messages[1].text


def test_header_counts_only_what_is_in_the_digest() -> None:
    items = {
        1: make(1),
        2: make(2, source="Two"),
        3: make(3, source="Three", topic="სპორტი"),
        4: make(4, source="Four", link="https://news.example/" + "&" * 1900),  # does not fit
    }
    text = build_messages(items, [[1, 2], [3], [4]], 7, 5, NOW)[0].text
    assert "\n2 სიახლე · 3 წყარო · 1 დუბლიკატი გაერთიანდა · 7 რეკლამა გამოტოვდა" in text
    assert " · 5 გამოტოვა თემების ფილტრმა\n" in text


@pytest.mark.parametrize("topic", get_args(Topic))
def test_every_topic_has_one_emoji(topic: str) -> None:
    text = build_messages({1: make(1, topic=topic)}, [[1]], 0, 0, NOW)[0].text
    assert f"{TOPIC_EMOJI[topic]} <b>{topic}</b>\n\n• " in text  # type: ignore[index]
    assert len(set(TOPIC_EMOJI.values())) == len(get_args(Topic))


def test_very_long_links_do_not_break_the_limit() -> None:
    long = "https://news.example/" + "a" * 1900
    story = [make(n, source=f"S{n}", link=long) for n in range(1, 6)]
    text = format_story(story)
    assert text.count("<a ") == 1
    # Every "&" becomes five characters, so this link does not fit at all.
    huge = make(9, link="https://news.example/" + "&" * 1900)
    assert format_story([huge]) == ""
    assert build_messages({9: huge}, [[9]], 0, 0, NOW) == []


def test_no_stories_means_no_message() -> None:
    assert build_messages({}, [], 0, 0, NOW) == []


# --- Sending ---


class FakeTelegram:
    """Gives the prepared answers one by one and remembers the requests."""

    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def busy(seconds: object) -> httpx.Response:
    return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": seconds}})


OK = httpx.Response(200, json={"ok": True, "result": {}})


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Do not really wait in tests, but remember for how long."""
    seconds: list[float] = []
    monkeypatch.setattr("radar.notify.time.sleep", seconds.append)
    return seconds


def test_message_goes_to_the_chat_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTelegram(OK)
    monkeypatch.setattr(notify, "new_client", fake)
    send_message(TOKEN, "987", "<b>ტექსტი</b>")
    request = fake.requests[0]
    assert str(request.url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert json.loads(request.content) == {
        "chat_id": "987",
        "text": "<b>ტექსტი</b>",
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }


def test_429_waits_as_long_as_telegram_asks(
    monkeypatch: pytest.MonkeyPatch, waits: list[float]
) -> None:
    fake = FakeTelegram(busy(7), OK)
    monkeypatch.setattr(notify, "new_client", fake)
    send_message(TOKEN, "987", "ტექსტი")
    assert waits == [7]
    assert len(fake.requests) == 2


@pytest.mark.parametrize(
    ("answers", "expected_waits"),
    [
        ([busy(3), busy(3), busy(3)], [3, 3, 3]),  # it gives up after three tries
        ([busy(3600)], []),  # an hour is too long
        ([busy("soon"), busy(None), busy(-1)], [5, 5, 5]),  # strange values
    ],
)
def test_429_does_not_go_on_forever(
    answers: list[httpx.Response],
    expected_waits: list[float],
    monkeypatch: pytest.MonkeyPatch,
    waits: list[float],
) -> None:
    monkeypatch.setattr(notify, "new_client", FakeTelegram(*answers))
    with pytest.raises(NotSentError):
        send_message(TOKEN, "987", "ტექსტი")
    assert waits == expected_waits


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(400, json={"ok": False, "description": "chat not found"}), NotSentError),
        (httpx.Response(401, text="not json"), NotSentError),
        (httpx.ConnectError("no network"), NotSentError),
        (httpx.ConnectTimeout("slow"), NotSentError),
        # After these, the message could already be in the chat.
        (httpx.ReadTimeout("slow"), UnknownDeliveryError),
        (httpx.RemoteProtocolError("closed"), UnknownDeliveryError),
        (httpx.Response(502), UnknownDeliveryError),
        (httpx.Response(200, text="not json"), UnknownDeliveryError),
        (httpx.Response(302, headers={"Location": "https://evil.example"}), UnknownDeliveryError),
    ],
)
def test_errors_say_if_the_message_can_be_sent_again(
    answer: httpx.Response | Exception,
    expected: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeTelegram(answer)
    monkeypatch.setattr(notify, "new_client", fake)
    with pytest.raises(expected) as caught:
        send_message(TOKEN, "987", "ტექსტი")
    assert TOKEN not in str(caught.value)
    assert len(fake.requests) == 1  # no hidden second try, and no redirect is followed
