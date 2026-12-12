"""Tests for bot helper logic such as this-week impact checks."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.ai_planner import CalendarActionPlan
from src.bot import plan_affects_this_week
from src.calendar_client import CalendarEvent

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
