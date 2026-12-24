"""Creates a sample report with invented news, to show what the page looks like.

It needs no keys and no internet: uv run python docs/sample_report.py
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from radar.models import AnalyzedItem, Topic
from radar.report import Numbers, build_report

FILE = Path("reports/sample.html")
NOW = datetime(2026, 12, 24, 14, 0, tzinfo=UTC)

# Topic, title, summary and sources. Everything is invented, also the names of the sites.
STORIES: list[tuple[Topic, str, str, list[str]]] = [
    (
        "ტექნოლოგია",
        "სკოლის მოსწავლეებმა ამინდის მინი-სადგური ააწყვეს",
        "იაფი ნაწილებით აწყობილი სადგური ტემპერატურას ყოველ საათში ზომავს.",
        ["Demo News", "Sample Daily"],
    ),
    (
        "ტექნოლოგია",
        "ბიბლიოთეკამ წიგნების საძიებო პროგრამა განაახლა",
        "ახალი ვერსია წიგნს სათაურის ნაწილითაც პოულობს და ტელეფონზეც მუშაობს.",
        ["Test Times"],
    ),
    (
        "საზოგადოება",
        "უბნის მცხოვრებლებმა პარკში ასი ხე დარგეს",
        "დარგვას დილიდან ოჯახები შეუერთდნენ. მორწყვის გრაფიკი მოხალისეებმა შეადგინეს.",
        ["Sample Daily", "Demo News", "Test Times"],
    ),
    (
        "საზოგადოება",
        "ქალაქის ბაზრობა შაბათს ერთი საათით ადრე გაიხსნება",
        "ორგანიზატორები სტუმრებს სთხოვენ, საკუთარი ჩანთები მიიტანონ.",
        ["Demo News"],
    ),
    (
        "საზოგადოება",
        "მოხალისეები უფროს ადამიანებს კომპიუტერს ასწავლიან",
        "უფასო გაკვეთილები კვირაში ორჯერ ტარდება და ერთ თვეს გრძელდება.",
        ["Example Post"],
    ),
    (
        "სპორტი",
        "სოფლის გუნდმა მეგობრული მატჩი ბოლო წუთზე მოიგო",
        "გადამწყვეტი გოლი სათადარიგო მოთამაშემ გაიტანა. მატჩი ანგარიშით 3:2 დასრულდა.",
        ["Test Times", "Example Post"],
    ),
    (
        "კულტურა",
        "ეზოს თეატრი ზამთრის ზღაპარს წარმოადგენს",
        "სპექტაკლში მეზობლები თამაშობენ, დეკორაციები კი ძველი მუყაოსგან გაკეთდა.",
        ["Sample Daily"],
    ),
    (
        "კულტურა",
        "ფოტოგამოფენა ძველ ეზოებს ეძღვნება",
        "გამოფენაზე ოცდაათი შავ-თეთრი ფოტოა. შესვლა თავისუფალია.",
        ["Demo News"],
    ),
    (
        "მსოფლიო",
        "მთის პატარა ქალაქმა ყველაზე გრძელი თოვლის გვირაბი ააშენა",
        "გვირაბი ერთ კვირაში აშენდა და დათბობამდე ღია იქნება.",
        ["Example Post", "Test Times"],
    ),
]


def make_stories() -> list[list[AnalyzedItem]]:
    stories = []
    for number, (topic, title, summary, sources) in enumerate(STORIES, start=1):
        story = [
            AnalyzedItem(
                source=source,
                title=title,
                link=f"https://news.example/{number}",  # ".example" sites can never exist
                published_at=NOW - timedelta(minutes=47 * number),
                description="",
                summary_ka=summary,
                topic=topic,
                is_ad=False,
                confidence=1,
            )
            for source in sources
        ]
        stories.append(story)
    return stories


def main() -> None:
    # Claude was not asked and nothing was left out, so all these numbers are really 0.
    numbers = Numbers(ads=0, unsure=0, off_topic=0, cost=0, tokens=0)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    page = build_report(make_stories(), {}, numbers, NOW)
    FILE.write_text(page, encoding="utf-8", newline="\n")
    print(f"Saved {FILE}")


if __name__ == "__main__":
    main()
