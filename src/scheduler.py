"""Schedule calculation helpers using local timezone."""

from __future__ import annotations

from datetime import datetime, time, timedelta, tzinfo


def next_weekly_run(
    now: datetime,
    target_weekday: int,
    hour: int,
    minute: int,
    tz: tzinfo,
) -> datetime:
    """Compute the next scheduled reminder datetime strictly after `now`."""
    if not (0 <= target_weekday <= 6):
        raise ValueError(f"target_weekday must be in 0..6, got {target_weekday}")

    local_now = now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    days_ahead = (target_weekday - local_now.weekday()) % 7
    candidate_date = local_now.date() + timedelta(days=days_ahead)
    candidate = datetime.combine(candidate_date, time(hour, minute), tzinfo=tz)

    if candidate <= local_now:
        candidate_date = candidate_date + timedelta(days=7)
        candidate = datetime.combine(candidate_date, time(hour, minute), tzinfo=tz)

    return candidate
