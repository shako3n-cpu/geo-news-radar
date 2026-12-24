"""Builds the digest and sends it to Telegram.

The digest goes only to the chat from .env. The program never reads messages from
Telegram, so nobody can give it commands there.
"""

import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from html import escape, unescape
from typing import Any, get_args

import httpx

from radar.fetch import new_client
from radar.models import AnalyzedItem, Topic
from radar.words import TOPIC_EMOJI, format_date

# Telegram accepts 4096 characters without the tags. We count the tags too, to be safe.
MAX_MESSAGE = 4096
MAX_STORY = 3800  # leaves space for the headings
MAX_TRIES = 3
MAX_WAIT_SECONDS = 60
PAUSE_SECONDS = 1  # Telegram asks for at most one message per second in a chat

# Telegram makes a link from plain text such as "site.ge", "1.2.3.4" or "@name". An invisible
# character (word joiner) after the dot or the "@" stops that.
AUTO_LINK = re.compile(r"\.(?=[^\W\d_])|(?<=\d)\.(?=\d+\.\d+\.\d)|@")


class NotSentError(Exception):
    """Telegram surely did not deliver the message, so it can be sent again later."""


class UnknownDeliveryError(Exception):
    """The connection broke, and nobody knows if the message was delivered."""


@dataclass
class Message:
    """One Telegram message, and the IDs of all the news items in it."""

    text: str
    item_ids: list[int] = field(default_factory=list)


def get_length(text: str) -> int:
    """Count like the Telegram apps do: most emoji count as two characters."""
    return len(text.encode("utf-16-le")) // 2


def make_safe(text: str) -> str:
    """Prepare text for Telegram: one line, no automatic links and no HTML."""
    text = " ".join(text.split())
    return escape(AUTO_LINK.sub(lambda match: match[0] + "\u2060", text))


def format_story(story: list[AnalyzedItem]) -> str:
    """Return the summary and a link to every source, or "" if no link fits."""
    text = f"• {make_safe(story[0].summary_ka)}\n"
    links: dict[str, str] = {}
    for item in story:
        # The link comes from the database, never from the answer of the model.
        link = f'<a href="{escape(item.link)}">{escape(item.source)}</a>'
        used = get_length(text + " · ".join(links.values()))
        if item.source not in links and used + get_length(link) + 3 <= MAX_STORY:
            links[item.source] = link
    return text + " · ".join(links.values()) + "\n\n" if links else ""


def format_header(
    stories: list[list[AnalyzedItem]], ads: int, off_topic: int, now: datetime
) -> str:
    """Return the name, the date and one line of statistics about the stories below it."""
    sources = {item.source for story in stories for item in story}
    merged = sum(len(story) - 1 for story in stories)
    # The last part is there only if the topic filter left something out.
    filtered = f" · {off_topic} გამოტოვა თემების ფილტრმა" if off_topic else ""
    return (
        f"📡 <b>Geo News Radar</b>\n{format_date(now)}\n"
        f"{len(stories)} სიახლე · {len(sources)} წყარო · "
        f"{merged} დუბლიკატი გაერთიანდა · {ads} რეკლამა გამოტოვდა{filtered}\n\n"
    )


def build_messages(
    items: dict[int, AnalyzedItem],
    stories: list[list[int]],
    ads: int,
    off_topic: int,
    now: datetime,
) -> list[Message]:
    """Put the stories into as few messages as possible, sorted by topic."""
    topics = get_args(Topic)
    blocks = []  # the text of each story and its item IDs
    for story in sorted(stories, key=lambda story: topics.index(items[story[0]].topic)):
        text = format_story([items[item_id] for item_id in story])
        if text:
            blocks.append((text, story))

    # Only the stories that are really in the digest are counted in the header.
    shown = [[items[item_id] for item_id in story] for _, story in blocks]
    messages = [Message(format_header(shown, ads, off_topic, now))]
    last_topic = ""
    for text, story in blocks:
        topic = items[story[0]].topic
        heading = f"{TOPIC_EMOJI[topic]} <b>{topic}</b>\n\n"
        block = text if topic == last_topic else heading + text
        # A story is added as one piece, so it is never cut in the middle.
        if get_length(messages[-1].text + block) > MAX_MESSAGE:
            messages.append(Message(""))
            block = heading + text  # the heading is repeated in the new message
        messages[-1].text += block
        messages[-1].item_ids += story
        last_topic = topic
    return [message for message in messages if message.item_ids]


def to_plain(text: str) -> str:
    """Remove the tags and long links of a message, to show it in the terminal."""
    return unescape(re.sub(r"<[^>]*>", "", text)).strip()


def send_message(token: str, chat_id: str, text: str) -> None:
    """Send one message. If Telegram says "too many requests", wait and try again."""
    for _ in range(MAX_TRIES):
        try:
            with new_client() as client:
                response = client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": text,
                        "parse_mode": "HTML",
                        "link_preview_options": {"is_disabled": True},
                    },
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise NotSentError(f"no connection to Telegram ({type(error).__name__})") from None
        except httpx.HTTPError as error:
            raise UnknownDeliveryError(type(error).__name__) from None

        answer = read_json(response)
        if response.status_code == 200 and answer.get("ok") is True:
            return
        if response.status_code < 400 or response.status_code >= 500:
            raise UnknownDeliveryError(f"Telegram answered with status {response.status_code}")
        if response.status_code != 429:
            raise NotSentError(f"{response.status_code} {str(answer.get('description', ''))[:200]}")
        wait = read_wait_seconds(answer)
        if wait > MAX_WAIT_SECONDS:
            raise NotSentError(f"Telegram asks us to wait {wait} seconds. Try again later.")
        time.sleep(wait)
    raise NotSentError(f"Telegram was busy {MAX_TRIES} times")


def read_json(response: httpx.Response) -> dict[str, Any]:
    """Return the JSON object of an answer, or {} if there is none."""
    try:
        answer = response.json()
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def read_wait_seconds(answer: dict[str, Any]) -> int:
    """Return the "retry_after" value of a 429 answer. Without it, wait 5 seconds."""
    parameters = answer.get("parameters")
    wait = parameters.get("retry_after") if isinstance(parameters, dict) else None
    return wait if isinstance(wait, int) and wait > 0 else 5
