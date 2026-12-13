"""Tests for Gemini AI calendar planner and action validation."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from src.ai_planner import AIPlannerError, GeminiCalendarPlanner, parse_action_plan
from src.calendar_client import CalendarEvent

TOKYO = ZoneInfo("Asia/Tokyo")
NY = ZoneInfo("America/New_York")

SAMPLE_EVENTS = [
    CalendarEvent(
        event_id="evt_sat_1",
        title="CN-EN Study Session",
        start=datetime(2026, 12, 12, 21, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 12, 22, 30, tzinfo=TOKYO),
        is_all_day=False,
        recurring_event_id="master_cn_en",
    ),
    CalendarEvent(
        event_id="evt_test_sun",
        title="test",
        start=datetime(2026, 12, 13, 15, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 13, 16, 0, tzinfo=TOKYO),
        is_all_day=False,
        event_timezone="America/New_York",
    ),
]


def test_parse_delete_plan() -> None:
    raw = json.dumps(
        {
            "action": "delete",
            "scope": "single",
            "summary_reason": "Cancel this week's CN-EN Study Session.",
            "target_event_id": "evt_sat_1",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "delete"
    assert plan.scope == "single"
    assert plan.target_event is not None
    assert plan.target_event.event_id == "evt_sat_1"


def test_parse_create_wall_clock_tokyo_converts_to_ny() -> None:
    # 13:00 JST on Sunday Dec 13, 2026 = 23:00 EST on Saturday Dec 12 in America/New_York
    # Weekly BYDAY must align to NY weekday (SA), NOT Tokyo weekday (SU), otherwise Google adds an extra Monday occurrence.
    raw = json.dumps(
        {
            "action": "create",
            "scope": "series",
            "summary_reason": "Create weekly Sunday 1pm JST event registered in New York time.",
            "target_event_id": None,
            "title": "test",
            "input_timezone": "Asia/Tokyo",
            "start": "2026-12-13T13:00:00",
            "end": "2026-12-13T14:00:00",
            "recurrence_rrule": "RRULE:FREQ=WEEKLY;BYDAY=SU",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "create"
    assert plan.event_timezone == "America/New_York"
    assert plan.recurrence_rrule == "RRULE:FREQ=WEEKLY;BYDAY=SA"
    assert plan.start == datetime(2026, 12, 12, 23, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 0, 0, tzinfo=NY)


def test_parse_create_wall_clock_ny_directly() -> None:
    raw = json.dumps(
        {
            "action": "create",
            "scope": "single",
            "summary_reason": "Create Sunday 3pm New York time event.",
            "target_event_id": None,
            "title": "test",
            "input_timezone": "America/New_York",
            "start": "2026-12-13T15:00:00",
            "end": "2026-12-13T16:00:00",
            "recurrence_rrule": None,
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "create"
    assert plan.event_timezone == "America/New_York"
    assert plan.start == datetime(2026, 12, 13, 15, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 16, 0, tzinfo=NY)


def test_parse_strips_accidental_z_suffix_for_non_utc_input_timezone() -> None:
    raw = json.dumps(
        {
            "action": "create",
            "scope": "single",
            "summary_reason": "Create Sunday 3pm Tokyo event even if model appended Z.",
            "title": "test",
            "input_timezone": "Asia/Tokyo",
            "start": "2026-12-13T15:00:00Z",
            "end": "2026-12-13T16:00:00Z",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 13, 1, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 2, 0, tzinfo=NY)


def test_invalid_input_timezone_raises_planner_error() -> None:
    raw = json.dumps(
        {
            "action": "create",
            "title": "test",
            "input_timezone": "Invalid/Zone",
            "start": "2026-12-13T15:00:00",
        }
    )
    with pytest.raises(AIPlannerError):
        parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)


def test_parse_update_make_existing_event_weekly_recurring() -> None:
    raw = json.dumps(
        {
            "action": "update",
            "scope": "series",
            "summary_reason": "Make the Sunday test event repeat weekly on Sundays.",
            "target_event_id": "evt_test_sun",
            "recurrence_rrule": "FREQ=WEEKLY;BYDAY=SU",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "update"
    assert plan.target_event == SAMPLE_EVENTS[1]
    assert plan.recurrence_rrule == "RRULE:FREQ=WEEKLY;BYDAY=SU"
    assert plan.event_timezone == "America/New_York"


def test_parse_update_preserves_duration_and_converts_to_ny() -> None:
    raw = json.dumps(
        {
            "action": "update",
            "summary_reason": "Move CN-EN Study Session 1 hour later.",
            "target_event_id": "evt_sat_1",
            "start": "2026-12-12T22:00:00+09:00",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "update"
    assert plan.event_timezone == "America/New_York"
    assert plan.start == datetime(2026, 12, 12, 8, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 12, 9, 30, tzinfo=NY)


def test_parse_unknown_target_id_falls_back_to_clarify() -> None:
    raw = json.dumps(
        {
            "action": "delete",
            "summary_reason": "Delete hallucinated event.",
            "target_event_id": "non_existent_id",
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "clarify"


def test_gemini_planner_includes_weekday_and_strict_single_rule() -> None:
    captured_prompt = ""

    async def fake_requester(url: str, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
        nonlocal captured_prompt
        captured_prompt = body["systemInstruction"]["parts"][0]["text"]
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "action": "create",
                                        "scope": "single",
                                        "summary_reason": "Re-add this Sunday's 15:00 JST test event.",
                                        "target_event_id": None,
                                        "title": "test",
                                        "start": "2026-12-13T15:00:00+09:00",
                                        "end": "2026-12-13T16:00:00+09:00",
                                        "recurrence_rrule": None,
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

    planner = GeminiCalendarPlanner(api_key="fake-key", requester=fake_requester)
    plan = asyncio.run(
        planner.plan(
            instruction="Re-add this Sunday's 3pm test event",
            events=SAMPLE_EVENTS,
            now=datetime(2026, 12, 13, 1, 25, tzinfo=TOKYO),
            default_timezone=TOKYO,
        )
    )
    assert "Sunday, 2026-12-13T01:25:00+09:00" in captured_prompt
    assert "Current datetime (America/New_York): Saturday, 2026-12-12T11:25:00-05:00" in captured_prompt
    assert "Known events (all start/end below are in Asia/Tokyo):" in captured_prompt
    assert '"event_timezone"' not in captured_prompt
    assert "ONE-TIME vs RECURRING (STRICT)" in captured_prompt
    assert plan.action == "create"
    assert plan.recurrence_rrule is None
    assert plan.event_timezone == "America/New_York"
    assert plan.start == datetime(2026, 12, 13, 1, 0, tzinfo=NY)


def test_parse_update_relative_shift_minutes_ignores_tz_confusion() -> None:
    # Target event evt_sat_1 is 21:00-22:30 JST on Dec 12 = 07:00-08:30 EST on Dec 12.
    # Shifting +60m must yield 08:00-09:30 EST (22:00-23:30 JST), even if input_timezone is set.
    raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Delay CN-EN Study Session by 1 hour.",
            "target_event_id": "evt_sat_1",
            "input_timezone": "America/New_York",
            "start": None,
            "end": None,
            "shift_minutes": 60,
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.action == "update"
    assert plan.event_timezone == "America/New_York"
    assert plan.start == datetime(2026, 12, 12, 8, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 12, 9, 30, tzinfo=NY)


def test_parse_update_relative_shift_minutes_negative() -> None:
    raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Move test event 30 minutes earlier.",
            "target_event_id": "evt_test_sun",
            "shift_minutes": -30,
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 13, 0, 30, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 1, 30, tzinfo=NY)


def test_parse_invalid_or_zero_shift_minutes() -> None:
    zero_raw = json.dumps(
        {
            "action": "update",
            "target_event_id": "evt_sat_1",
            "shift_minutes": 0,
        }
    )
    assert parse_action_plan(zero_raw, SAMPLE_EVENTS, TOKYO).action == "clarify"

    for bad_val in ("abc", True, 12.5):
        bad_raw = json.dumps(
            {
                "action": "update",
                "target_event_id": "evt_sat_1",
                "shift_minutes": bad_val,
            }
        )
        with pytest.raises(AIPlannerError):
            parse_action_plan(bad_raw, SAMPLE_EVENTS, TOKYO)


def test_parse_update_duration_delta_shorten_and_extend() -> None:
    # evt_sat_1 is 21:00-22:30 JST (07:00-08:30 EST). Shortening by 30m keeps start at 07:00 EST and moves end to 08:00 EST.
    shorten_raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Shorten CN-EN Study Session by 30 minutes.",
            "target_event_id": "evt_sat_1",
            "shift_minutes": None,
            "duration_delta_minutes": -30,
        }
    )
    plan = parse_action_plan(shorten_raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 12, 7, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 12, 8, 0, tzinfo=NY)

    # Extending evt_test_sun (01:00-02:00 EST) by 60m keeps start at 01:00 EST and moves end to 03:00 EST.
    extend_raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Extend test event by 1 hour.",
            "target_event_id": "evt_test_sun",
            "duration_delta_minutes": 60,
        }
    )
    extend_plan = parse_action_plan(extend_raw, SAMPLE_EVENTS, TOKYO)
    assert extend_plan.start == datetime(2026, 12, 13, 1, 0, tzinfo=NY)
    assert extend_plan.end == datetime(2026, 12, 13, 3, 0, tzinfo=NY)


def test_parse_update_combined_shift_and_duration_delta() -> None:
    # Start 30m later while keeping end fixed: shift=+30, duration_delta=-30.
    raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Start CN-EN Study Session 30m later with same end time.",
            "target_event_id": "evt_sat_1",
            "shift_minutes": 30,
            "duration_delta_minutes": -30,
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 12, 7, 30, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 12, 8, 30, tzinfo=NY)


def test_parse_update_duration_delta_too_short_raises() -> None:
    raw = json.dumps(
        {
            "action": "update",
            "target_event_id": "evt_sat_1",
            "duration_delta_minutes": -90,
        }
    )
    with pytest.raises(AIPlannerError):
        parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)


def test_parse_update_target_duration_minutes_across_midnight() -> None:
    midnight_event = CalendarEvent(
        event_id="evt_jp_en",
        title="Japanese-English study",
        start=datetime(2026, 12, 13, 23, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 14, 2, 30, tzinfo=TOKYO),
        is_all_day=False,
    )
    raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "summary_reason": "Change the duration of Japanese-English study to 1 hour.",
            "target_event_id": "evt_jp_en",
            "duration_minutes": 60,
        }
    )
    plan = parse_action_plan(raw, [midnight_event], TOKYO)
    assert plan.start == datetime(2026, 12, 13, 9, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 10, 0, tzinfo=NY)


def test_parse_update_duration_minutes_with_new_start_and_shift() -> None:
    new_start_raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "target_event_id": "evt_sat_1",
            "input_timezone": "Asia/Tokyo",
            "start": "2026-12-13T15:00:00",
            "duration_minutes": 90,
        }
    )
    plan = parse_action_plan(new_start_raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 13, 1, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 2, 30, tzinfo=NY)

    shift_raw = json.dumps(
        {
            "action": "update",
            "scope": "single",
            "target_event_id": "evt_sat_1",
            "shift_minutes": 60,
            "duration_minutes": 120,
        }
    )
    shift_plan = parse_action_plan(shift_raw, SAMPLE_EVENTS, TOKYO)
    assert shift_plan.start == datetime(2026, 12, 12, 8, 0, tzinfo=NY)
    assert shift_plan.end == datetime(2026, 12, 12, 10, 0, tzinfo=NY)


def test_parse_create_with_duration_minutes() -> None:
    raw = json.dumps(
        {
            "action": "create",
            "scope": "single",
            "title": "Study Session",
            "input_timezone": "Asia/Tokyo",
            "start": "2026-12-13T15:00:00",
            "end": None,
            "duration_minutes": 90,
        }
    )
    plan = parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)
    assert plan.start == datetime(2026, 12, 13, 1, 0, tzinfo=NY)
    assert plan.end == datetime(2026, 12, 13, 2, 30, tzinfo=NY)


def test_parse_invalid_duration_minutes_raises() -> None:
    for bad_duration in (0, -30, "abc", False):
        raw = json.dumps(
            {
                "action": "update",
                "target_event_id": "evt_sat_1",
                "duration_minutes": bad_duration,
            }
        )
        with pytest.raises(AIPlannerError):
            parse_action_plan(raw, SAMPLE_EVENTS, TOKYO)


def test_invalid_json_raises_planner_error() -> None:
    with pytest.raises(AIPlannerError):
        parse_action_plan("not json at all", SAMPLE_EVENTS, TOKYO)


def test_gemini_planner_retries_503_and_succeeds() -> None:
    attempts = 0
    sleep_delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_delays.append(seconds)

    async def fake_requester(url: str, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise AIPlannerError(
                "Gemini API error (503): This model is currently experiencing high demand.",
                status_code=503,
            )
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "action": "delete",
                                        "scope": "single",
                                        "summary_reason": "Cancel this week's CN-EN Study Session.",
                                        "target_event_id": "evt_sat_1",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

    planner = GeminiCalendarPlanner(
        api_key="fake-key",
        requester=fake_requester,
        sleep=fake_sleep,
    )
    plan = asyncio.run(
        planner.plan(
            instruction="Cancel this Saturday's session",
            events=SAMPLE_EVENTS,
            now=datetime(2026, 12, 13, 10, 5, tzinfo=TOKYO),
            default_timezone=TOKYO,
        )
    )
    assert attempts == 3
    assert sleep_delays == [3.0, 3.0]
    assert plan.action == "delete"
    assert plan.target_event == SAMPLE_EVENTS[0]


def test_gemini_planner_raises_after_max_503_retries() -> None:
    attempts = 0
    sleep_delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_delays.append(seconds)

    async def fake_requester(url: str, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        raise AIPlannerError(
            "Gemini API error (503): This model is currently experiencing high demand.",
        )

    planner = GeminiCalendarPlanner(
        api_key="fake-key",
        requester=fake_requester,
        sleep=fake_sleep,
    )
    with pytest.raises(AIPlannerError, match="Gemini API error \\(503\\)"):
        asyncio.run(
            planner.plan(
                instruction="Cancel this Saturday's session",
                events=SAMPLE_EVENTS,
                now=datetime(2026, 12, 13, 10, 5, tzinfo=TOKYO),
                default_timezone=TOKYO,
            )
        )

    assert attempts == 3
    assert sleep_delays == [3.0, 3.0]


def test_gemini_planner_does_not_retry_non_503_errors() -> None:
    attempts = 0
    sleep_delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_delays.append(seconds)

    async def fake_requester(url: str, api_key: str, body: dict[str, Any]) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        raise AIPlannerError("Gemini API error (400): Bad request", status_code=400)

    planner = GeminiCalendarPlanner(
        api_key="fake-key",
        requester=fake_requester,
        sleep=fake_sleep,
    )
    with pytest.raises(AIPlannerError, match="400"):
        asyncio.run(
            planner.plan(
                instruction="Cancel this Saturday's session",
                events=SAMPLE_EVENTS,
                now=datetime(2026, 12, 13, 10, 5, tzinfo=TOKYO),
                default_timezone=TOKYO,
            )
        )

    assert attempts == 1
    assert sleep_delays == []
