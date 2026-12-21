"""Tests for bot helper logic such as this-week impact checks."""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.ai_planner import CalendarActionPlan
from src.bot import StudyScheduleBot, plan_affects_this_week
from src.calendar_client import CachedSchedule, CalendarEvent
from src.config import BotConfig

TOKYO = ZoneInfo("Asia/Tokyo")
THIS_START = datetime(2026, 12, 7, 0, 0, tzinfo=TOKYO)
THIS_END = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)

EV_THIS_WEEK = CalendarEvent(
    event_id="e_this",
    title="Study Session",
    start=datetime(2026, 12, 12, 21, 0, tzinfo=TOKYO),
    end=datetime(2026, 12, 12, 22, 30, tzinfo=TOKYO),
    is_all_day=False,
    recurring_event_id="master_1",
)
EV_NEXT_WEEK = CalendarEvent(
    event_id="e_next",
    title="Study Session",
    start=datetime(2026, 12, 19, 21, 0, tzinfo=TOKYO),
    end=datetime(2026, 12, 19, 22, 30, tzinfo=TOKYO),
    is_all_day=False,
    recurring_event_id="master_1",
)


def test_create_this_week_vs_next_week() -> None:
    plan_this = CalendarActionPlan(
        action="create",
        summary_reason="Add this Sunday",
        title="Extra",
        start=datetime(2026, 12, 13, 15, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 13, 16, 0, tzinfo=TOKYO),
    )
    assert plan_affects_this_week(plan_this, [EV_THIS_WEEK, EV_NEXT_WEEK], THIS_START, THIS_END) is True

    plan_next = CalendarActionPlan(
        action="create",
        summary_reason="Add next Tuesday",
        title="Extra",
        start=datetime(2026, 12, 15, 15, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 15, 16, 0, tzinfo=TOKYO),
    )
    assert plan_affects_this_week(plan_next, [EV_THIS_WEEK, EV_NEXT_WEEK], THIS_START, THIS_END) is False


def test_delete_next_week_single_vs_series() -> None:
    single_next = CalendarActionPlan(
        action="delete",
        summary_reason="Cancel next week only",
        scope="single",
        target_event=EV_NEXT_WEEK,
    )
    assert plan_affects_this_week(single_next, [EV_THIS_WEEK, EV_NEXT_WEEK], THIS_START, THIS_END) is False

    series_delete = CalendarActionPlan(
        action="delete",
        summary_reason="Delete series",
        scope="series",
        target_event=EV_NEXT_WEEK,
    )
    assert plan_affects_this_week(series_delete, [EV_THIS_WEEK, EV_NEXT_WEEK], THIS_START, THIS_END) is True


def test_update_moving_next_week_into_this_week() -> None:
    move_in = CalendarActionPlan(
        action="update",
        summary_reason="Move next week event to this Sunday",
        scope="single",
        target_event=EV_NEXT_WEEK,
        start=datetime(2026, 12, 13, 20, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 13, 21, 0, tzinfo=TOKYO),
    )
    assert plan_affects_this_week(move_in, [EV_THIS_WEEK, EV_NEXT_WEEK], THIS_START, THIS_END) is True


def test_overnight_previous_week_event_does_not_affect_this_week() -> None:
    overnight_prev = CalendarEvent(
        event_id="e_overnight",
        title="Japanese-English study",
        start=datetime(2026, 12, 6, 23, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 7, 2, 30, tzinfo=TOKYO),
        is_all_day=False,
    )
    plan_delete = CalendarActionPlan(
        action="delete",
        summary_reason="Cancel overnight Sunday event",
        scope="single",
        target_event=overnight_prev,
    )
    assert plan_affects_this_week(plan_delete, [overnight_prev, EV_THIS_WEEK], THIS_START, THIS_END) is False


def test_sync_calendar_does_not_notify_by_default(tmp_path: Path) -> None:
    class _FakeCalendar:
        supports_write = False
        calendar_web_url = None

        def __init__(self, events: list[CalendarEvent]) -> None:
            self.events = events

        async def get_schedule(self, force_refresh: bool = False, now: datetime | None = None) -> CachedSchedule:
            return CachedSchedule(
                source="fake",
                synced_at=THIS_START,
                this_week_start=THIS_START,
                this_week_end=THIS_END,
                next_week_start=THIS_END,
                next_week_end=datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO),
                events=self.events,
            )

    config = BotConfig(
        discord_token="test",
        discord_guild_id=None,
        google_calendar_id=None,
        google_service_account_file=None,
        ical_url="https://example.com/cal.ics",
        calendar_web_url=None,
        gemini_api_key=None,
        gemini_model="gemini-2.5-flash",
        guild_settings_file=tmp_path / "guild_settings.json",
        calendar_snapshot_file=tmp_path / "calendar_snapshot.json",
    )
    cal = _FakeCalendar([EV_THIS_WEEK])
    bot = StudyScheduleBot(config=config, calendar_client=cal)  # type: ignore[arg-type]

    notified_calls = 0

    async def _fake_notify(**kwargs: object) -> list[str]:
        nonlocal notified_calls
        notified_calls += 1
        return ["#schedule"]

    bot.notify_schedule_updated = _fake_notify  # type: ignore[method-assign]

    async def _run() -> None:
        _, changed_first, notified_first = await bot.sync_calendar()
        assert changed_first is False
        assert notified_first == []

        cal.events = [EV_THIS_WEEK, EV_NEXT_WEEK]
        _, changed_second, notified_second = await bot.sync_calendar()
        assert changed_second is True
        assert notified_second == []
        assert notified_calls == 0

    asyncio.run(_run())
