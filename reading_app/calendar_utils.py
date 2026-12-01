"""Calendar helpers for the 달력 tab: month grids, day grouping, and time ranges.

Memo times come from the server in UTC. Days are shown in the user's local time zone
(or in the tz passed in, which keeps the tests independent of the machine).
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, timezone, tzinfo


def local_date(iso: str, tz: tzinfo | None = None) -> date:
    """The calendar day of an ISO timestamp, in the given or the local time zone."""
    moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).date()


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def month_weeks(year: int, month: int) -> list[list[date | None]]:
    """Weeks starting on Sunday. Days outside the month are None."""
    weeks = calendar.Calendar(firstweekday=6).monthdatescalendar(year, month)
    return [[d if d.month == month else None for d in week] for week in weeks]


def month_range_utc(year: int, month: int, tz: tzinfo | None = None) -> tuple[str, str]:
    """ISO start (inclusive) and end (exclusive) of a local month, as UTC timestamps."""
    next_year, next_month = add_months(year, month, 1)

    def utc(y: int, m: int) -> str:
        # A naive datetime is read as local time by astimezone(); an explicit tz is used as given.
        return datetime(y, m, 1, tzinfo=tz).astimezone(timezone.utc).isoformat(timespec="seconds")

    return utc(year, month), utc(next_year, next_month)


def group_by_day(memos: list[dict], tz: tzinfo | None = None) -> dict[date, list[dict]]:
    days: dict[date, list[dict]] = defaultdict(list)
    for memo in memos:
        days[local_date(memo["created_at"], tz)].append(memo)
    return dict(days)


def weekday_labels() -> list[str]:
    return ["일", "월", "화", "수", "목", "금", "토"]
