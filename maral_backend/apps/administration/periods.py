"""Date-range handling shared by the dashboard, the reports and the Django Admin pages."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from apps.common.exceptions import InvalidFilter

DEFAULT_DAYS = 30
MAX_DAYS = 366


@dataclass(frozen=True)
class DateRange:
    """`date_from` and `date_to` are inclusive calendar days in the server time zone; `end` is exclusive."""

    date_from: date
    date_to: date
    start: datetime
    end: datetime

    def as_dict(self) -> dict:
        return {
            "from": self.date_from.isoformat(),
            "to": self.date_to.isoformat(),
            "timezone": str(timezone.get_current_timezone()),
        }


def _parse_day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise InvalidFilter(f"`{name}` must be a date in YYYY-MM-DD format.") from None


def build_range(date_from: date, date_to: date) -> DateRange:
    if date_to < date_from:
        raise InvalidFilter("`date_to` cannot be before `date_from`.")
    if (date_to - date_from).days + 1 > MAX_DAYS:
        raise InvalidFilter(f"The date range cannot be longer than {MAX_DAYS} days.")
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), tz)
    return DateRange(date_from, date_to, start, end)


def parse_range(params) -> DateRange:
    """`date_from` / `date_to` query parameters; default is the last 30 days including today."""
    today = timezone.localdate()
    raw_to, raw_from = params.get("date_to"), params.get("date_from")
    date_to = _parse_day(raw_to, "date_to") if raw_to else today
    date_from = _parse_day(raw_from, "date_from") if raw_from else date_to - timedelta(days=DEFAULT_DAYS - 1)
    return build_range(date_from, date_to)
