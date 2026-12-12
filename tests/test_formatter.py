"""Tests for Discord Embed message formatting."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from src.calendar_client import CalendarEvent
from src.formatter import build_schedule_embed

TOKYO = ZoneInfo("Asia/Tokyo")
NY = ZoneInfo("America/New_York")


def test_build_schedule_embed_empty() -> None:
    start = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    end = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)

    embed = build_schedule_embed(
        events=[],
        window_start=start,
        window_end=end,
        local_tz=TOKYO,
        display_timezones=[TOKYO],
        scope_label="This Week",
        calendar_web_url="https://calendar.google.com/calendar/embed?src=test",
    )

    assert "This Week's Study Sessions (None Scheduled)" in (embed.title or "")
    assert "No study sessions are scheduled" in (embed.description or "")
    assert "12/14 - 12/20" in (embed.description or "")
    assert "Synced from [Google Calendar](https://calendar.google.com/calendar/embed?src=test)" in (
        embed.description or ""
    )
    assert embed.url == "https://calendar.google.com/calendar/embed?src=test"
    assert len(embed.fields) == 0


def test_build_schedule_embed_with_events() -> None:
    start = datetime(2026, 12, 7, 0, 0, tzinfo=TOKYO)
    end = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    events = [
        CalendarEvent(
            event_id="1",
            title="Saturday Night Study Session",
            start=datetime(2026, 12, 12, 21, 0, tzinfo=TOKYO),
            end=datetime(2026, 12, 12, 22, 30, tzinfo=TOKYO),
            is_all_day=False,
            location="Voice #study",
            description="<b>Chapter 12</b> discussion",
        )
    ]

    embed = build_schedule_embed(
        events=events,
        window_start=start,
        window_end=end,
        local_tz=TOKYO,
        display_timezones=[TOKYO, NY],
        scope_label="This Week",
        calendar_web_url="https://calendar.google.com/calendar/embed?src=test",
    )

    assert "1 session" in (embed.title or "")
    assert "Synced from [Google Calendar](https://calendar.google.com/calendar/embed?src=test)" in (
        embed.description or ""
    )
    assert "Cancelled or deleted events disappear automatically" not in (embed.footer.text or "")
    assert len(embed.fields) == 1
    field = embed.fields[0]
    assert field.name == "1. Saturday Night Study Session"
    assert "<t:" in (field.value or "")
    assert "Tokyo" in (field.value or "")
    assert "US Eastern" in (field.value or "")
    assert "Chapter 12 discussion" in (field.value or "")
    assert "Voice #study" in (field.value or "")
