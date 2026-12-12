"""Tests for weekly scheduler calculation."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.scheduler import next_weekly_run

TOKYO = ZoneInfo("Asia/Tokyo")


def test_next_weekly_run_same_day_before_time() -> None:
    # Monday 2026-12-14 09:00 -> Monday 2026-12-14 10:00
    now = datetime(2026, 12, 14, 9, 0, tzinfo=TOKYO)
    nxt = next_weekly_run(now, target_weekday=0, hour=10, minute=0, tz=TOKYO)
    assert nxt == datetime(2026, 12, 14, 10, 0, tzinfo=TOKYO)


def test_next_weekly_run_same_day_exact_or_after_moves_next_week() -> None:
    now = datetime(2026, 12, 14, 10, 0, tzinfo=TOKYO)
    nxt = next_weekly_run(now, target_weekday=0, hour=10, minute=0, tz=TOKYO)
    assert nxt == datetime(2026, 12, 21, 10, 0, tzinfo=TOKYO)


def test_next_weekly_run_later_in_week() -> None:
    # Sunday 2026-12-13 00:06 -> Friday 2026-12-18 20:00
    now = datetime(2026, 12, 13, 0, 6, tzinfo=TOKYO)
    nxt = next_weekly_run(now, target_weekday=4, hour=20, minute=0, tz=TOKYO)
    assert nxt == datetime(2026, 12, 18, 20, 0, tzinfo=TOKYO)
