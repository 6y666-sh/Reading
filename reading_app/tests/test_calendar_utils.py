import sys
from datetime import date, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import calendar_utils as cal  # noqa: E402

KST = timezone(timedelta(hours=9))


def test_local_date_uses_the_given_time_zone():
    # 15:30 UTC on Nov 24 is already Nov 25 in Korea.
    assert cal.local_date("2026-11-24T15:30:00+00:00", KST) == date(2026, 11, 25)
    assert cal.local_date("2026-11-24T15:30:00+00:00", timezone.utc) == date(2026, 11, 24)


def test_local_date_accepts_z_suffix_and_naive_times():
    assert cal.local_date("2026-11-24T10:00:00Z", timezone.utc) == date(2026, 11, 24)
    assert cal.local_date("2026-11-24T10:00:00", timezone.utc) == date(2026, 11, 24)


def test_add_months_wraps_years():
    assert cal.add_months(2026, 12, 1) == (2027, 1)
    assert cal.add_months(2026, 1, -1) == (2025, 12)
    assert cal.add_months(2026, 5, 0) == (2026, 5)
    assert cal.add_months(2026, 1, 14) == (2027, 3)


def test_month_weeks_start_on_sunday_and_cover_the_month():
    weeks = cal.month_weeks(2026, 11)  # Nov 1, 2026 is a Sunday
    assert weeks[0][0] == date(2026, 11, 1)
    days = [d for week in weeks for d in week if d]
    assert days[0] == date(2026, 11, 1) and days[-1] == date(2026, 11, 30)
    assert len(days) == 30
    assert all(len(week) == 7 for week in weeks)


def test_month_weeks_blank_days_outside_the_month():
    weeks = cal.month_weeks(2026, 12)  # Dec 1, 2026 is a Tuesday
    assert weeks[0][:2] == [None, None]
    assert weeks[0][2] == date(2026, 12, 1)


def test_month_range_is_utc_and_half_open():
    start, end = cal.month_range_utc(2026, 11, KST)
    assert start == "2026-10-31T15:00:00+00:00"
    assert end == "2026-11-30T15:00:00+00:00"


def test_month_range_crosses_the_year():
    start, end = cal.month_range_utc(2026, 12, timezone.utc)
    assert start == "2026-12-01T00:00:00+00:00"
    assert end == "2027-01-01T00:00:00+00:00"


def test_group_by_day_collects_memos_per_local_day():
    memos = [
        {"id": 1, "created_at": "2026-11-24T10:00:00+00:00"},
        {"id": 2, "created_at": "2026-11-24T12:00:00+00:00"},
        {"id": 3, "created_at": "2026-11-24T16:00:00+00:00"},  # Nov 25 in Korea
    ]
    days = cal.group_by_day(memos, KST)
    assert [m["id"] for m in days[date(2026, 11, 24)]] == [1, 2]
    assert [m["id"] for m in days[date(2026, 11, 25)]] == [3]


def test_weekday_labels_start_with_sunday():
    labels = cal.weekday_labels()
    assert labels[0] == "일" and labels[-1] == "토" and len(labels) == 7
