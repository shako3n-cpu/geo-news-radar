"""A fake Claude API for the tests: no network and no costs.

The real "anthropic" library runs, so the tests see exactly what we would send.
"""

import json
from typing import Any

import anthropic
import httpx2

from radar.models import NewsItem


def make_entry(item_id: int, **changes: Any) -> dict[str, Any]:
    """A correct analysis. The keyword arguments replace or add fields."""
    entry = {
        "item_id": item_id,
        "summary_ka": "მთავრობამ ახალი პროგრამა წარადგინა.",
        "topic": "პოლიტიკა",
        "is_ad": False,
        "organizations": ["მთავრობა"],
        "places": ["თბილისი"],
        "confidence": 0.9,
    }
    return entry | changes


def make_answer(*entries: dict[str, Any]) -> str:
    return json.dumps({"analyses": entries}, ensure_ascii=False)


class FakeClaude:
    """Gives the prepared answers one by one and remembers every paid request."""

    def __init__(self, *answers: str | int | Exception, stop_reason: str = "end_turn") -> None:
        # text: a normal answer, number: an HTTP error status, exception: a network error
        self.answers = list(answers)
        self.stop_reason = stop_reason
        self.requests: list[dict[str, Any]] = []
        self.input_tokens = 1000
        self.output_tokens = 500
        transport = httpx2.MockTransport(self.answer)
        self.client = anthropic.Anthropic(
            api_key="fake", max_retries=0, http_client=httpx2.Client(transport=transport)
        )

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/count_tokens"):
            return httpx2.Response(200, json={"input_tokens": self.input_tokens})
        self.requests.append(json.loads(request.content))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            error = {"type": "error", "error": {"type": "api_error", "message": "broken"}}
            return httpx2.Response(answer, json=error)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-5-6",
                "content": [{"type": "text", "text": answer}],
                "stop_reason": self.stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens},
            },
        )

    def sent_items(self, number: int = 0) -> list[dict[str, Any]]:
        """Return the news items inside one request."""
        text = self.requests[number]["messages"][0]["content"]
        items: list[dict[str, Any]] = json.loads(
            text.removeprefix("<news>").removesuffix("</news>")
        )
        return items


def make_item(number: int, title: str = "ამბავი", description: str = "აღწერა") -> NewsItem:
    return NewsItem(
        source="Test",
        title=title,
        link=f"https://news.example/{number}",
        published_at="2026-12-24T12:00:00+00:00",  # type: ignore[arg-type]
        description=description,
    )
