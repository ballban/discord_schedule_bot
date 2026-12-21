"""Tests for public iCal parsing, Google Calendar Service Account client, and caching."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.calendar_client import (
    CachedSchedule,
    CalendarEvent,
    CalendarSnapshotStore,
    GoogleCalendarServiceClient,
    PublicICalClient,
    get_two_week_bounds,
    has_overlapping_changes,
    normalize_calendar_url,
    parse_google_api_event,
    parse_ical_events,
)

TOKYO = ZoneInfo("Asia/Tokyo")

SAMPLE_ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:study-weekly@example.com
DTSTART;TZID=America/Los_Angeles:20261212T040000
DTEND;TZID=America/Los_Angeles:20261212T053000
RRULE:FREQ=WEEKLY;COUNT=3
EXDATE;TZID=America/Los_Angeles:20261219T040000
SUMMARY:Saturday Night Study Session
LOCATION:Discord Voice #1
DESCRIPTION:<b>Chapter 12</b> discussion
END:VEVENT
BEGIN:VEVENT
UID:cancelled-evt@example.com
DTSTART;TZID=Asia/Tokyo:20261213T090000
DTEND;TZID=Asia/Tokyo:20261213T103000
STATUS:CANCELLED
SUMMARY:Cancelled Session
END:VEVENT
BEGIN:VEVENT
UID:all-day@example.com
DTSTART;VALUE=DATE:20261213
DTEND;VALUE=DATE:20261214
SUMMARY:Sunday Study Break
END:VEVENT
END:VCALENDAR
"""


class _FakeRequest:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def execute(self) -> Any:
        return self._payload


class _FakeEventsResource:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def list(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("list", kwargs))
        return _FakeRequest(
            {
                "items": [
                    {
                        "id": "evt_1",
                        "status": "confirmed",
                        "summary": "Saturday Study Session",
                        "start": {"dateTime": "2026-12-12T21:00:00+09:00"},
                        "end": {"dateTime": "2026-12-12T22:30:00+09:00"},
                    }
                ]
            }
        )

    def insert(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("insert", kwargs))
        body = kwargs["body"]
        return _FakeRequest({"id": "created_1", "status": "confirmed", **body})

    def patch(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("patch", kwargs))
        return _FakeRequest(
            {
                "id": kwargs["eventId"],
                "status": "confirmed",
                "summary": kwargs["body"].get("summary", "Updated Session"),
                "start": kwargs["body"].get("start", {"dateTime": "2026-12-12T22:00:00+09:00"}),
                "end": kwargs["body"].get("end", {"dateTime": "2026-12-12T23:30:00+09:00"}),
            }
        )

    def delete(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("delete", kwargs))
        return _FakeRequest(None)


class _FakeService:
    def __init__(self) -> None:
        self._events = _FakeEventsResource()

    def events(self) -> _FakeEventsResource:
        return self._events


def test_normalize_calendar_url_variants() -> None:
    direct = "https://calendar.google.com/calendar/ical/abc%40group.calendar.google.com/public/basic.ics"
    assert normalize_calendar_url(direct) == direct

    webcal = "webcal://calendar.google.com/calendar/ical/abc%40group.calendar.google.com/public/basic.ics"
    assert normalize_calendar_url(webcal) == direct

    embed = "https://calendar.google.com/calendar/embed?src=abc@group.calendar.google.com&ctz=Asia/Tokyo"
    assert normalize_calendar_url(embed) == direct

    cid_b64 = base64.urlsafe_b64encode(b"abc@group.calendar.google.com").decode("ascii").rstrip("=")
    cid_url = f"https://calendar.google.com/calendar/u/0?cid={cid_b64}"
    assert normalize_calendar_url(cid_url) == direct


def test_parse_ical_events_recurrence_exdate_and_cancelled() -> None:
    window_start = datetime(2026, 12, 7, 0, 0, tzinfo=TOKYO)
    window_end = datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO)

    events = parse_ical_events(
        ics_bytes=SAMPLE_ICS,
        window_start=window_start,
        window_end=window_end,
        local_tz=TOKYO,
    )

    titles = [e.title for e in events]
    assert titles == [
        "Saturday Night Study Session",
        "Sunday Study Break",
        "Saturday Night Study Session",
    ]


def test_get_two_week_bounds() -> None:
    now = datetime(2026, 12, 13, 15, 0, tzinfo=TOKYO)
    this_start, this_end, next_start, next_end = get_two_week_bounds(now)
    assert this_start.date().isoformat() == "2026-12-07"
    assert this_end.date().isoformat() == "2026-12-14"
    assert next_start == this_end
    assert next_end.date().isoformat() == "2026-12-21"
    assert this_start.utcoffset() == timedelta(hours=9)

    # Sunday 11:00 EST is Monday 01:00 JST -> week bounds must follow Asia/Tokyo.
    now_ny = datetime(2026, 12, 20, 11, 0, tzinfo=ZoneInfo("America/New_York"))
    ny_this_start, ny_this_end, _, _ = get_two_week_bounds(now_ny)
    assert ny_this_start == datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)
    assert ny_this_end == datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO)


def test_events_in_range_filters_by_start_time_only() -> None:
    prev_start = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    prev_end = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)
    this_start = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)
    this_end = datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO)

    overnight_prev_event = CalendarEvent(
        event_id="overnight_1",
        title="Japanese-English study",
        start=datetime(2026, 12, 20, 23, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 21, 2, 30, tzinfo=TOKYO),
        is_all_day=False,
    )
    exact_boundary_event = CalendarEvent(
        event_id="boundary_1",
        title="Monday Midnight Start",
        start=datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 21, 1, 0, tzinfo=TOKYO),
        is_all_day=False,
    )
    schedule = CachedSchedule(
        source="Google Calendar (cal)",
        synced_at=this_start,
        this_week_start=this_start,
        this_week_end=this_end,
        next_week_start=this_end,
        next_week_end=this_end + timedelta(days=7),
        events=[overnight_prev_event, exact_boundary_event],
    )

    assert [e.event_id for e in schedule.events_in_range(prev_start, prev_end)] == ["overnight_1"]
    assert [e.event_id for e in schedule.events_in_range(this_start, this_end)] == ["boundary_1"]


def test_public_ical_client_daily_cache() -> None:
    fetch_calls = 0

    async def fake_fetcher(url: str) -> bytes:
        nonlocal fetch_calls
        fetch_calls += 1
        return SAMPLE_ICS

    url = "https://calendar.google.com/calendar/embed?src=study@group.calendar.google.com"
    client = PublicICalClient(ical_url=url, fetcher=fake_fetcher, cache_ttl=timedelta(hours=24))

    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=TOKYO)
    sched1 = asyncio.run(client.get_schedule(now=t0))
    assert fetch_calls == 1
    assert len(sched1.events_in_range(sched1.this_week_start, sched1.this_week_end)) == 2

    t1 = datetime(2026, 12, 12, 18, 0, tzinfo=TOKYO)
    asyncio.run(client.get_schedule(now=t1))
    assert fetch_calls == 1

    asyncio.run(client.get_schedule(force_refresh=True, now=t1))
    assert fetch_calls == 2


def test_google_service_client_read_write() -> None:
    fake_service = _FakeService()
    client = GoogleCalendarServiceClient(
        calendar_id="study@group.calendar.google.com",
        service_account_file=Path("dummy.json"),
        service=fake_service,
    )
    assert client.supports_write is True

    sched = asyncio.run(client.get_schedule(now=datetime(2026, 12, 12, 10, 0, tzinfo=TOKYO)))
    assert len(sched.events) == 1
    assert sched.events[0].event_id == "evt_1"

    created = asyncio.run(
        client.create_event(
            title="Extra Session",
            start=datetime(2026, 12, 15, 21, 0, tzinfo=TOKYO),
            end=datetime(2026, 12, 15, 22, 0, tzinfo=TOKYO),
            event_timezone="America/New_York",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=TU"],
        )
    )
    assert created.event_id == "created_1"
    assert created.title == "Extra Session"
    insert_body = fake_service.events().calls[1][1]["body"]
    assert insert_body["start"]["timeZone"] == "America/New_York"
    assert insert_body["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=TU"]

    updated = asyncio.run(
        client.update_event(
            event_id="evt_1",
            title="Renamed Session",
            event_timezone="Asia/Tokyo",
            recurrence=["RRULE:FREQ=WEEKLY;BYDAY=SA"],
            fallback_start=datetime(2026, 12, 12, 21, 0, tzinfo=TOKYO),
            fallback_end=datetime(2026, 12, 12, 22, 30, tzinfo=TOKYO),
        )
    )
    assert updated.title == "Renamed Session"
    patch_body = fake_service.events().calls[2][1]["body"]
    assert patch_body["start"]["timeZone"] == "Asia/Tokyo"
    assert patch_body["recurrence"] == ["RRULE:FREQ=WEEKLY;BYDAY=SA"]

    asyncio.run(client.delete_event("evt_1"))
    assert [c[0] for c in fake_service.events().calls] == ["list", "insert", "patch", "delete"]


def test_parse_google_api_event_cancelled_returns_none() -> None:
    assert parse_google_api_event({"id": "x", "status": "cancelled"}, TOKYO) is None


def test_snapshot_change_detection_and_monday_rollover(tmp_path: Path) -> None:
    store = CalendarSnapshotStore(tmp_path / "data" / "snapshot.json")
    assert store.load() is None

    # Sunday Dec 13 -> this week Dec 7..14, next week Dec 14..21
    sun_this_start = datetime(2026, 12, 7, 0, 0, tzinfo=TOKYO)
    sun_this_end = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    sun_next_start = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    sun_next_end = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)

    ev_dec12 = CalendarEvent(
        event_id="e1",
        title="Sat Session",
        start=datetime(2026, 12, 12, 21, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 12, 22, 30, tzinfo=TOKYO),
        is_all_day=False,
    )
    ev_dec19 = CalendarEvent(
        event_id="e2",
        title="Next Sat Session",
        start=datetime(2026, 12, 19, 21, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 19, 22, 30, tzinfo=TOKYO),
        is_all_day=False,
    )

    sched_sun = CachedSchedule(
        source="Google Calendar (cal)",
        synced_at=datetime(2026, 12, 13, 1, 0, tzinfo=TOKYO),
        this_week_start=sun_this_start,
        this_week_end=sun_this_end,
        next_week_start=sun_next_start,
        next_week_end=sun_next_end,
        events=[ev_dec12, ev_dec19],
    )
    snap = store.save(sched_sun)
    loaded = store.load()
    assert loaded == snap

    # Same window, unchanged events -> False
    assert has_overlapping_changes(snap, sched_sun) is False

    # Monday Dec 14 rollover -> this week Dec 14..21, next week Dec 21..28 (new event on Dec 26)
    mon_this_start = datetime(2026, 12, 14, 0, 0, tzinfo=TOKYO)
    mon_this_end = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)
    mon_next_start = datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO)
    mon_next_end = datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO)
    ev_dec26 = CalendarEvent(
        event_id="e3",
        title="Future Sat Session",
        start=datetime(2026, 12, 26, 21, 0, tzinfo=TOKYO),
        end=datetime(2026, 12, 26, 22, 30, tzinfo=TOKYO),
        is_all_day=False,
    )
    sched_mon_same = CachedSchedule(
        source="Google Calendar (cal)",
        synced_at=datetime(2026, 12, 14, 1, 0, tzinfo=TOKYO),
        this_week_start=mon_this_start,
        this_week_end=mon_this_end,
        next_week_start=mon_next_start,
        next_week_end=mon_next_end,
        events=[ev_dec19, ev_dec26],
    )
    # Overlapping window is Dec 14..21; ev_dec19 is unchanged -> NO false positive
    assert has_overlapping_changes(snap, sched_mon_same) is False

    # If ev_dec19 was cancelled on Monday -> overlap changed -> True
    sched_mon_cancelled = CachedSchedule(
        source="Google Calendar (cal)",
        synced_at=datetime(2026, 12, 14, 1, 0, tzinfo=TOKYO),
        this_week_start=mon_this_start,
        this_week_end=mon_this_end,
        next_week_start=mon_next_start,
        next_week_end=mon_next_end,
        events=[ev_dec26],
    )
    assert has_overlapping_changes(snap, sched_mon_cancelled) is True
