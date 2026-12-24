"""Georgian words and signs that both the Telegram digest and the HTML report use."""

from datetime import datetime, timedelta, timezone

from radar.models import Topic

GEORGIAN_TIME = timezone(timedelta(hours=4))

# Written here, because Python can name days and months in Georgian only on some computers.
DAYS = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი", "შაბათი", "კვირა"]
MONTHS = [
    "იანვარი",
    "თებერვალი",
    "მარტი",
    "აპრილი",
    "მაისი",
    "ივნისი",
    "ივლისი",
    "აგვისტო",
    "სექტემბერი",
    "ოქტომბერი",
    "ნოემბერი",
    "დეკემბერი",
]

TOPIC_EMOJI: dict[Topic, str] = {
    "პოლიტიკა": "🏛️",
    "ეკონომიკა": "💰",
    "ტექნოლოგია": "💻",
    "საზოგადოება": "👥",
    "სპორტი": "⚽",
    "კულტურა": "🎭",
    "მსოფლიო": "🌍",
    "სხვა": "📌",
}

# The names for RADAR_TOPICS in .env, because Latin letters are safer there.
TOPIC_NAMES: dict[str, Topic] = {
    "politics": "პოლიტიკა",
    "economy": "ეკონომიკა",
    "technology": "ტექნოლოგია",
    "society": "საზოგადოება",
    "sport": "სპორტი",
    "culture": "კულტურა",
    "world": "მსოფლიო",
    "other": "სხვა",
}


def format_date(moment: datetime) -> str:
    """Return the date in Georgia, for example "ხუთშაბათი, 24 დეკემბერი, 2026"."""
    local = moment.astimezone(GEORGIAN_TIME)
    return f"{DAYS[local.weekday()]}, {local.day} {MONTHS[local.month - 1]}, {local.year}"
