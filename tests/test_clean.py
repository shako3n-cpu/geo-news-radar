import pytest

from radar.clean import clean_text, shorten


def test_html_becomes_plain_georgian_text() -> None:
    html = "<p>თბილისში <b>თო</b>ვს &amp; ცივა</p><p>მეორე&nbsp;აბზაცი</p>"
    assert clean_text(html, 500) == "თბილისში თოვს & ცივა მეორე აბზაცი"


@pytest.mark.parametrize(
    "html",
    [
        "ამბავი<script>alert('x')</script>",
        "ამბავი<style>p {color: red}</style>",
        "ამბავი<img src=x onerror=alert(1)>",
        "ამბავი<!-- hidden comment -->",
        "ამბავი<script>never closed",
    ],
)
def test_code_and_tags_are_removed(html: str) -> None:
    assert clean_text(html, 500) == "ამბავი"


def test_invisible_characters_are_removed() -> None:
    # U+202E reverses the text on the screen, U+200B is a space with no width.
    assert clean_text("ახა\u202eლი\u200b ამბავი\x00", 500) == "ახალი ამბავი"


@pytest.mark.parametrize("words", ["appeared first on", "first appeared on"])
def test_wordpress_ending_is_removed(words: str) -> None:
    ending = f'<p>The post <a href="#">სათაური</a> {words} <a href="#">საიტი</a>.</p>'
    assert clean_text("<p>აღწერა.</p>" + ending, 500) == "აღწერა."
    assert clean_text(ending, 500) == ""


def test_long_text_is_cut_at_a_word() -> None:
    assert shorten("ერთი ორი სამი", 10) == "ერთი ორი…"
    assert shorten("ერთი", 4) == "ერთი"


def test_result_is_never_longer_than_the_limit() -> None:
    assert len(clean_text("ა" * 1000, 300)) == 300
    assert len(clean_text("სიტყვა " * 100_000, 300)) <= 300
