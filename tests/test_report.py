"""Tests of the HTML report: the page itself and the "radar report" command."""

import base64
import hashlib
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from test_digest import APPLES, FILE, add_items
from test_icons import SVG, make_ico, make_jpeg, make_png
from test_notify import NOW, make
from typer.testing import CliRunner

from radar import cli, db, icons, notify
from radar.models import AnalyzedItem
from radar.report import Numbers, build_report

NUMBERS = Numbers(ads=9, unsure=2, off_topic=15, cost=0.2799, tokens=72783)
REPORT = Path("reports/report.html")


class TagCollector(HTMLParser):
    """Collects the tags as a browser would see them."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


def build(*stories: list[AnalyzedItem], images: dict[str, bytes] | None = None) -> str:
    return build_report(list(stories), images or {}, NUMBERS, NOW)


def test_page_shows_the_news_and_the_statistics() -> None:
    page = build([make(1), make(2, source="Two")], [make(3, topic="სპორტი", title="გოლი")])
    text = " ".join(re.sub(r"<[^>]*>", " ", page.split("<body>")[1]).split())
    assert "პარასკევი, 25 დეკემბერი, 2026" in text
    assert "სიახლე 2 წყარო 2 დუბლიკატი გაერთიანდა 1 რეკლამა გამოტოვდა 9" in text
    assert "$0.2799, 72 783 ტოკენი" in text
    assert "2 სიახლე აქ არ ჩანს" in text
    assert "15 სიახლე აქ არ ჩანს, რადგან მათი თემა" in text
    assert "სათაური ამბავი ნომერი 1." in text
    assert text.index("გოლი") > text.index("ამბავი ნომერი 1.")  # sport comes after politics
    assert "ეკონომიკა" not in text  # topics without news are left out
    assert 'href="https://news.example/1"' in page and 'href="https://news.example/2"' in page
    assert 'data-sources="0 1"' in page


def test_chart_compares_each_topic_with_the_largest() -> None:
    page = build([make(1)], [make(2)], [make(3, topic="სპორტი")])
    assert re.findall(r'<rect [^>]*width="([^"]+)"', page) == ["100.0%", "50.0%"]


def test_news_text_is_escaped() -> None:
    evil = '"><script>alert(1)</script><img src=x onerror=alert(1)>{{ 7 * 7 }}'
    story = make(
        source=evil[:40], title=evil, summary_ka=evil, link='https://news.example/"onclick="x'
    )
    page = build([story])
    tags = TagCollector(page).tags
    assert [tag for tag, _ in tags].count("script") == 1
    assert not [tag for tag, _ in tags if tag == "img"]
    assert not [name for _, attributes in tags for name in attributes if name.startswith("on")]
    assert "{{ 7 * 7 }}" in page  # text from the news is never a template
    assert "&lt;script&gt;alert(1)" in page


def test_policy_allows_only_our_own_style_and_script() -> None:
    page = build([make()])
    tags = TagCollector(page).tags
    policy = next(a["content"] for _, a in tags if a.get("http-equiv")) or ""
    rules = dict(rule.strip().split(" ", 1) for rule in policy.split(";"))
    for name in ("style", "script"):
        content = page.split(f"<{name}>")[1].split(f"</{name}>")[0]
        fingerprint = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
        assert rules[f"{name}-src"] == f"'sha256-{fingerprint}'"
    assert rules["default-src"] == rules["base-uri"] == rules["form-action"] == "'none'"
    assert rules["img-src"] == "data:"
    assert "unsafe" not in policy
    # The browser reads the policy only if it comes before the things that it controls.
    assert page.index("Content-Security-Policy") < page.index("<style>")


def test_page_loads_nothing_from_the_internet() -> None:
    page = build([make()], images={"One": make_png()})
    for tag, attributes in TagCollector(page).tags:
        assert tag not in ("link", "iframe", "object", "embed", "base", "form")
        if "src" in attributes:
            assert (attributes["src"] or "").startswith("data:image/")
        assert "style" not in attributes  # the policy would block it
        if "href" in attributes:  # only links that a person clicks
            assert tag == "a" and attributes["rel"] == "noopener noreferrer"
    style = page.split("<style>")[1].split("</style>")[0]
    assert "url(" not in style and "@import" not in style


def test_icon_or_first_letter_is_shown() -> None:
    page = build(
        [make(1, source="Png")], [make(2, source="ico")], [make(3, source="evil")], [make(4)],
        [make(5, source="Jpeg")],
        images={
            "Png": make_png(), "ico": make_ico(make_png()), "evil": SVG, "Jpeg": make_jpeg(),
        },
    )  # fmt: skip
    assert "data:image/png;base64," + base64.b64encode(make_png()).decode() in page
    assert "data:image/x-icon;base64," in page
    assert "data:image/jpeg;base64," in page
    assert "svg+xml" not in page
    letters = re.findall(
        r'<span class="icon letter color[0-5]" aria-hidden="true">(.)</span>', page
    )
    assert set(letters) == {"E", "O"}  # "evil" and "One"


def test_page_without_news_says_what_to_do() -> None:
    page = build()
    assert "ახალი ამბავი არ არის" in page
    assert "uv run radar collect" in page


# --- The command ---


@pytest.fixture(autouse=True)
def one_source() -> None:
    Path("sources.toml").write_text(
        '[[sources]]\nname = "Site1"\nurl = "https://one.example/feed"\n'
        'domains = ["one.example"]\n',
        encoding="utf-8",
    )


def test_report_is_written_without_calls_to_claude_or_telegram(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("the report must not do this")

    monkeypatch.setattr(cli, "new_client", forbidden)
    monkeypatch.setattr(notify, "send_message", forbidden)

    def fake_update(connection: object, source: object, now: datetime) -> bool:
        db.save_icon_try(connection, "https://one.example/feed", now)  # type: ignore[arg-type]
        db.save_icon(connection, "https://one.example/feed", make_png())  # type: ignore[arg-type]
        return True

    monkeypatch.setattr(icons, "update_icon", fake_update)
    add_items(APPLES, APPLES)
    connection = db.open_database(FILE)
    db.save_sent(connection, [1, 2], datetime.now(UTC))  # sent stories stay in the report
    connection.close()

    result = CliRunner().invoke(cli.app, ["report"])
    assert result.exit_code == 0
    assert "Site1: icon saved" in result.output
    assert "Saved 1 stories" in result.output
    page = REPORT.read_bytes()
    assert b"\r" not in page  # it would change the fingerprints in the policy
    assert "data:image/png" in page.decode() and APPLES in page.decode()

    # The icon is stored now, so the second run does not ask for it.
    monkeypatch.setattr(icons, "update_icon", forbidden)
    assert CliRunner().invoke(cli.app, ["report"]).exit_code == 0


def test_topic_filter_works_in_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(icons, "needs_icon", lambda *args: False)
    monkeypatch.setenv("RADAR_TOPICS", "sport")
    add_items("მთავრობის ამბავი")
    add_items("მატჩის ამბავი", topic="სპორტი")
    result = CliRunner().invoke(cli.app, ["report"])
    assert "Topic filter left out 1 items from the last 48 hours" in result.output
    page = REPORT.read_text(encoding="utf-8")
    assert "მატჩის ამბავი" in page
    assert "მთავრობის ამბავი" not in page and "პოლიტიკა" not in page
    assert "1 სიახლე აქ არ ჩანს, რადგან მათი თემა" in page


def test_dry_run_requests_and_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object) -> None:
        raise AssertionError("dry run must not do this")

    monkeypatch.setattr(icons, "download", forbidden)
    add_items(APPLES)
    before = FILE.read_bytes()
    result = CliRunner().invoke(cli.app, ["report", "--dry-run"])
    assert result.exit_code == 0
    assert "Site1: would request the icon" in result.output
    assert "Would write 1 stories" in result.output
    assert not REPORT.exists()
    assert FILE.read_bytes() == before


def test_tokens_of_today_are_counted() -> None:
    connection = db.open_database(FILE)
    for moment in (NOW, NOW - timedelta(days=1)):
        call = db.save_call(connection, "claude-sonnet-5-6", 0.06, moment)
        db.save_real_cost(connection, call, 1000, 500, 0.007)
    assert db.get_tokens_today(connection, NOW) == 1500
