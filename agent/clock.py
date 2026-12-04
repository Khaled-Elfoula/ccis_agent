"""One clock for the whole agent, in the university's timezone."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

RIYADH = ZoneInfo("Asia/Riyadh")


def now() -> datetime:
    """The current instant in Riyadh."""
    return datetime.now(RIYADH)


def today() -> date:
    """The current date in Riyadh, which is what the calendar rows are written in."""
    return now().date()


def to_riyadh(value: datetime) -> datetime:
    """Move an aware datetime into Riyadh time; a naive one is read as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(RIYADH)
