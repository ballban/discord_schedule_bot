"""Calendar clients: Google Calendar API (Service Account read/write) and public iCal fallback."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol
from urllib.parse import parse_qs, quote, urlparse
from zoneinfo import ZoneInfo

import aiohttp
import icalendar
import recurring_ical_events
from google.oauth2 import service_account
from googleapiclient.discovery import build

GOOGLE_CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
DEFAULT_EVENT_TIMEZONE = "America/New_York"
DEFAULT_WEEK_TIMEZONE = "Asia/Tokyo"


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    """Normalized representation of a calendar event."""

    event_id: str
    title: str
    start: datetime
    end: datetime
    is_all_day: bool
    location: str | None = None
    description: str | None = None
    event_timezone: str | None = None
    recurring_event_id: str | None = None


@dataclass(frozen=True, slots=True)
class CachedSchedule:
    """Cached events covering this week and next week."""

    source: str
    synced_at: datetime
    this_week_start: datetime
    this_week_end: datetime
    next_week_start: datetime
    next_week_end: datetime
    events: list[CalendarEvent]

    def events_in_range(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        """Return events whose start time falls within [start, end)."""
        return [ev for ev in self.events if start <= ev.start < end]


class CalendarBackend(Protocol):
    """Unified interface for calendar backends."""

    supports_write: bool
    calendar_web_url: str | None

    async def get_schedule(
        self,
        force_refresh: bool = False,
        now: datetime | None = None,
    ) -> CachedSchedule: ...

    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
    ) -> CalendarEvent: ...

    async def update_event(
        self,
        event_id: str,
        title: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
        fallback_start: datetime | None = None,
        fallback_end: datetime | None = None,
    ) -> CalendarEvent: ...

    async def delete_event(self, event_id: str) -> None: ...


def get_local_timezone() -> tzinfo:
    """Return the system's current local timezone."""
    tz = datetime.now().astimezone().tzinfo
    assert tz is not None
    return tz


def get_two_week_bounds(
    now: datetime | None = None,
    week_tz: tzinfo | None = None,
) -> tuple[datetime, datetime, datetime, datetime]:
    """Return (this_week_start, this_week_end, next_week_start, next_week_end).

    Weeks run Monday 00:00:00 (inclusive) through next Monday 00:00:00 (exclusive)
    in `week_tz` (defaults to `Asia/Tokyo`).
    """
    tz = week_tz or ZoneInfo(DEFAULT_WEEK_TIMEZONE)
    current = (now or datetime.now(tz)).astimezone(tz)
    monday_date = current.date() - timedelta(days=current.weekday())
    this_week_start = datetime.combine(monday_date, time.min, tzinfo=tz)
    this_week_end = this_week_start + timedelta(days=7)
    next_week_start = this_week_end
    next_week_end = next_week_start + timedelta(days=7)
    return this_week_start, this_week_end, next_week_start, next_week_end


def normalize_calendar_url(raw_url: str) -> str:
    """Normalize a Google Calendar public link or webcal URL into an HTTPS .ics URL."""
    url = raw_url.strip()
    if not url:
        raise ValueError("Calendar URL cannot be empty")

    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r} (expected https:// or webcal://)")

    host = parsed.netloc.lower()
    if "calendar.google.com" in host:
        query = parse_qs(parsed.query)
        if "/embed" in parsed.path and "src" in query and query["src"]:
            cal_id = query["src"][0].strip()
            encoded = quote(cal_id, safe="")
            return f"https://calendar.google.com/calendar/ical/{encoded}/public/basic.ics"

        if "cid" in query and query["cid"]:
            cid = query["cid"][0].strip()
            padded = cid + "=" * (-len(cid) % 4)
            try:
                decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").strip()
                if "@" in decoded:
                    encoded = quote(decoded, safe="")
                    return f"https://calendar.google.com/calendar/ical/{encoded}/public/basic.ics"
            except Exception:
                pass

    return url


def _to_aware_datetime(value: date | datetime, local_tz: tzinfo) -> tuple[datetime, bool]:
    """Convert an icalendar date or datetime into an aware local datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=local_tz), False
        return value.astimezone(local_tz), False

    return datetime.combine(value, time.min, tzinfo=local_tz), True


def parse_ical_events(
    ics_bytes: bytes,
    window_start: datetime,
    window_end: datetime,
    local_tz: tzinfo | None = None,
) -> list[CalendarEvent]:
    """Parse an iCal payload and expand recurring events within [window_start, window_end)."""
    tz = local_tz or get_local_timezone()
    calendar = icalendar.Calendar.from_ical(ics_bytes)
    expanded = recurring_ical_events.of(calendar).between(window_start, window_end)

    events: list[CalendarEvent] = []
    for component in expanded:
        if component.name != "VEVENT":
            continue

        status = str(component.get("STATUS", "")).strip().upper()
        if status == "CANCELLED":
            continue

        dtstart_prop = component.get("DTSTART")
        if dtstart_prop is None:
            continue

        start_dt, is_all_day = _to_aware_datetime(dtstart_prop.dt, tz)

        dtend_prop = component.get("DTEND")
        if dtend_prop is not None:
            end_dt, _ = _to_aware_datetime(dtend_prop.dt, tz)
        else:
            duration_prop = component.get("DURATION")
            if duration_prop is not None:
                end_dt = start_dt + duration_prop.dt
            elif is_all_day:
                end_dt = start_dt + timedelta(days=1)
            else:
                end_dt = start_dt + timedelta(hours=1)

        title = str(component.get("SUMMARY", "(Untitled Event)")).strip() or "(Untitled Event)"
        location = str(component.get("LOCATION", "")).strip() or None
        description = str(component.get("DESCRIPTION", "")).strip() or None
        uid = str(component.get("UID", "")).strip()
        tzid = dtstart_prop.params.get("TZID") if hasattr(dtstart_prop, "params") else None

        events.append(
            CalendarEvent(
                event_id=uid,
                title=title,
                start=start_dt,
                end=end_dt,
                is_all_day=is_all_day,
                location=location,
                description=description,
                event_timezone=str(tzid) if tzid else None,
            )
        )

    events.sort(key=lambda ev: (ev.start, ev.title))
    return events


async def fetch_url_bytes(url: str, timeout_seconds: float = 20.0) -> bytes:
    """Download raw iCal bytes over HTTP."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    headers = {"User-Agent": "DiscordStudyScheduleBot/1.0"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as response:
            if response.status >= 400:
                raise RuntimeError(f"HTTP {response.status} while fetching calendar URL")
            return await response.read()


def _derive_google_web_url_from_ical(ical_url: str) -> str | None:
    parsed = urlparse(ical_url)
    if "calendar.google.com" not in parsed.netloc.lower():
        return None
    parts = [p for p in parsed.path.split("/") if p]
    # Expected format: /calendar/ical/<url_encoded_calendar_id>/...
    if len(parts) >= 3 and parts[0] == "calendar" and parts[1] == "ical":
        return f"https://calendar.google.com/calendar/embed?src={parts[2]}"
    return "https://calendar.google.com/calendar/r"


class PublicICalClient:
    """Read-only calendar client backed by a public iCal (.ics) URL."""

    supports_write = False

    def __init__(
        self,
        ical_url: str,
        fetcher: Callable[[str], Awaitable[bytes]] | None = None,
        cache_ttl: timedelta = timedelta(hours=24),
    ) -> None:
        self.ical_url = normalize_calendar_url(ical_url)
        self.calendar_web_url = _derive_google_web_url_from_ical(self.ical_url)
        self._fetcher = fetcher or fetch_url_bytes
        self._cache_ttl = cache_ttl
        self._cache: CachedSchedule | None = None

    async def get_schedule(
        self,
        force_refresh: bool = False,
        now: datetime | None = None,
    ) -> CachedSchedule:
        """Return cached this-week + next-week events, refreshing if missing, stale, or forced."""
        local_tz = get_local_timezone()
        current = (now or datetime.now(local_tz)).astimezone(local_tz)
        this_start, this_end, next_start, next_end = get_two_week_bounds(current)

        if (
            not force_refresh
            and self._cache is not None
            and self._cache.this_week_start == this_start
            and (current - self._cache.synced_at) < self._cache_ttl
        ):
            return self._cache

        raw_bytes = await self._fetcher(self.ical_url)
        events = parse_ical_events(
            ics_bytes=raw_bytes,
            window_start=this_start,
            window_end=next_end,
            local_tz=local_tz,
        )
        self._cache = CachedSchedule(
            source=self.ical_url,
            synced_at=current,
            this_week_start=this_start,
            this_week_end=this_end,
            next_week_start=next_start,
            next_week_end=next_end,
            events=events,
        )
        return self._cache

    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
    ) -> CalendarEvent:
        raise RuntimeError("Read-only iCal URL does not support creating events.")

    async def update_event(
        self,
        event_id: str,
        title: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
        fallback_start: datetime | None = None,
        fallback_end: datetime | None = None,
    ) -> CalendarEvent:
        raise RuntimeError("Read-only iCal URL does not support updating events.")

    async def delete_event(self, event_id: str) -> None:
        raise RuntimeError("Read-only iCal URL does not support deleting events.")


def _parse_google_boundary(boundary: dict[str, Any], local_tz: tzinfo) -> tuple[datetime, bool, str | None]:
    if "dateTime" in boundary:
        dt = datetime.fromisoformat(boundary["dateTime"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=local_tz)
        return dt.astimezone(local_tz), False, boundary.get("timeZone")

    if "date" in boundary:
        parsed_date = date.fromisoformat(boundary["date"])
        return datetime.combine(parsed_date, time.min, tzinfo=local_tz), True, boundary.get("timeZone")

    raise ValueError(f"Unsupported Google Calendar boundary format: {boundary!r}")


def parse_google_api_event(raw_event: dict[str, Any], local_tz: tzinfo) -> CalendarEvent | None:
    """Convert a Google Calendar API v3 event resource into a CalendarEvent."""
    if raw_event.get("status") == "cancelled":
        return None

    start_raw = raw_event.get("start")
    end_raw = raw_event.get("end")
    if not start_raw or not end_raw:
        return None

    start_dt, is_all_day, event_tz = _parse_google_boundary(start_raw, local_tz)
    end_dt, _, _ = _parse_google_boundary(end_raw, local_tz)
    title = (raw_event.get("summary") or "(Untitled Event)").strip() or "(Untitled Event)"
    location = (raw_event.get("location") or "").strip() or None
    description = (raw_event.get("description") or "").strip() or None

    return CalendarEvent(
        event_id=str(raw_event.get("id", "")),
        title=title,
        start=start_dt,
        end=end_dt,
        is_all_day=is_all_day,
        location=location,
        description=description,
        event_timezone=str(event_tz) if event_tz else None,
        recurring_event_id=raw_event.get("recurringEventId"),
    )


def _build_google_dt_payload(dt: datetime, event_timezone: str | None) -> dict[str, str]:
    if event_timezone:
        localized = dt.astimezone(ZoneInfo(event_timezone))
        return {"dateTime": localized.isoformat(), "timeZone": event_timezone}
    return {"dateTime": dt.isoformat()}


class GoogleCalendarServiceClient:
    """Read/write calendar client backed by Google Calendar API v3 and a Service Account."""

    supports_write = True

    def __init__(
        self,
        calendar_id: str,
        service_account_file: Path,
        cache_ttl: timedelta = timedelta(hours=24),
        service: Any | None = None,
    ) -> None:
        self.calendar_id = calendar_id
        self.calendar_web_url = (
            f"https://calendar.google.com/calendar/embed?src={quote(calendar_id, safe='')}"
        )
        self.service_account_file = service_account_file
        self._cache_ttl = cache_ttl
        self._service = service
        self._cache: CachedSchedule | None = None

    def _get_service(self) -> Any:
        if self._service is None:
            credentials = service_account.Credentials.from_service_account_file(
                str(self.service_account_file),
                scopes=GOOGLE_CALENDAR_SCOPES,
            )
            self._service = build(
                "calendar",
                "v3",
                credentials=credentials,
                cache_discovery=False,
            )
        return self._service

    def _fetch_events_sync(
        self,
        window_start: datetime,
        window_end: datetime,
        local_tz: tzinfo,
    ) -> list[CalendarEvent]:
        service = self._get_service()
        time_min = window_start.astimezone(timezone.utc).isoformat()
        time_max = window_end.astimezone(timezone.utc).isoformat()

        events: list[CalendarEvent] = []
        page_token: str | None = None

        while True:
            request = service.events().list(
                calendarId=self.calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                showDeleted=False,
                pageToken=page_token,
            )
            response = request.execute()
            for item in response.get("items", []):
                parsed = parse_google_api_event(item, local_tz)
                if parsed is not None:
                    events.append(parsed)

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        events.sort(key=lambda ev: (ev.start, ev.title))
        return events

    async def get_schedule(
        self,
        force_refresh: bool = False,
        now: datetime | None = None,
    ) -> CachedSchedule:
        """Return cached this-week + next-week events from Google Calendar API."""
        local_tz = get_local_timezone()
        current = (now or datetime.now(local_tz)).astimezone(local_tz)
        this_start, this_end, next_start, next_end = get_two_week_bounds(current)

        if (
            not force_refresh
            and self._cache is not None
            and self._cache.this_week_start == this_start
            and (current - self._cache.synced_at) < self._cache_ttl
        ):
            return self._cache

        events = await asyncio.to_thread(self._fetch_events_sync, this_start, next_end, local_tz)
        self._cache = CachedSchedule(
            source=f"Google Calendar ({self.calendar_id})",
            synced_at=current,
            this_week_start=this_start,
            this_week_end=this_end,
            next_week_start=next_start,
            next_week_end=next_end,
            events=events,
        )
        return self._cache

    def _create_event_sync(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None,
        description: str | None,
        event_timezone: str | None,
        recurrence: list[str] | None,
    ) -> CalendarEvent:
        effective_tz = event_timezone or DEFAULT_EVENT_TIMEZONE
        body: dict[str, Any] = {
            "summary": title,
            "start": _build_google_dt_payload(start, effective_tz),
            "end": _build_google_dt_payload(end, effective_tz),
        }
        if location is not None:
            body["location"] = location
        if description is not None:
            body["description"] = description
        if recurrence:
            body["recurrence"] = recurrence

        created = self._get_service().events().insert(calendarId=self.calendar_id, body=body).execute()
        parsed = parse_google_api_event(created, get_local_timezone())
        if parsed is None:
            raise RuntimeError("Google Calendar returned an invalid created event")
        return parsed

    async def create_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
    ) -> CalendarEvent:
        created = await asyncio.to_thread(
            self._create_event_sync,
            title,
            start,
            end,
            location,
            description,
            event_timezone,
            recurrence,
        )
        self._cache = None
        return created

    def _update_event_sync(
        self,
        event_id: str,
        title: str | None,
        start: datetime | None,
        end: datetime | None,
        location: str | None,
        description: str | None,
        event_timezone: str | None,
        recurrence: list[str] | None,
        fallback_start: datetime | None,
        fallback_end: datetime | None,
    ) -> CalendarEvent:
        body: dict[str, Any] = {}
        if title is not None:
            body["summary"] = title

        effective_tz = event_timezone or DEFAULT_EVENT_TIMEZONE
        effective_start = start or (fallback_start if (recurrence or event_timezone) else None)
        effective_end = end or (fallback_end if (recurrence or event_timezone) else None)

        if effective_start is not None:
            body["start"] = _build_google_dt_payload(effective_start, effective_tz)
        if effective_end is not None:
            body["end"] = _build_google_dt_payload(effective_end, effective_tz)
        if location is not None:
            body["location"] = location
        if description is not None:
            body["description"] = description
        if recurrence is not None:
            body["recurrence"] = recurrence

        updated = (
            self._get_service()
            .events()
            .patch(calendarId=self.calendar_id, eventId=event_id, body=body)
            .execute()
        )
        parsed = parse_google_api_event(updated, get_local_timezone())
        if parsed is None:
            raise RuntimeError("Google Calendar returned an invalid updated event")
        return parsed

    async def update_event(
        self,
        event_id: str,
        title: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        location: str | None = None,
        description: str | None = None,
        event_timezone: str | None = None,
        recurrence: list[str] | None = None,
        fallback_start: datetime | None = None,
        fallback_end: datetime | None = None,
    ) -> CalendarEvent:
        updated = await asyncio.to_thread(
            self._update_event_sync,
            event_id,
            title,
            start,
            end,
            location,
            description,
            event_timezone,
            recurrence,
            fallback_start,
            fallback_end,
        )
        self._cache = None
        return updated

    def _delete_event_sync(self, event_id: str) -> None:
        self._get_service().events().delete(calendarId=self.calendar_id, eventId=event_id).execute()

    async def delete_event(self, event_id: str) -> None:
        await asyncio.to_thread(self._delete_event_sync, event_id)
        self._cache = None


@dataclass(frozen=True, slots=True)
class EventFingerprint:
    """Normalized snapshot of an event for change detection."""

    event_id: str
    title: str
    start_ts: int
    end_ts: int
    is_all_day: bool
    location: str | None
    description: str | None

    @classmethod
    def from_event(cls, event: CalendarEvent) -> EventFingerprint:
        return cls(
            event_id=event.event_id,
            title=event.title,
            start_ts=int(event.start.timestamp()),
            end_ts=int(event.end.timestamp()),
            is_all_day=event.is_all_day,
            location=event.location,
            description=event.description,
        )

    def overlaps(self, window_start_ts: int, window_end_ts: int) -> bool:
        return self.end_ts > window_start_ts and self.start_ts < window_end_ts

    def sort_key(self) -> tuple[int, int, str, str]:
        return (self.start_ts, self.end_ts, self.title, self.event_id)


@dataclass(frozen=True, slots=True)
class CalendarSnapshot:
    """Persisted snapshot of a two-week calendar sync."""

    source: str
    window_start_ts: int
    window_end_ts: int
    events: list[EventFingerprint]


def has_overlapping_changes(previous: CalendarSnapshot, current: CachedSchedule) -> bool:
    """Return True if events changed within the overlapping window of previous and current syncs.

    Comparing only the overlapping window prevents false-positive alerts when Monday rolls over.
    """
    if previous.source != current.source:
        return False

    curr_start_ts = int(current.this_week_start.timestamp())
    curr_end_ts = int(current.next_week_end.timestamp())
    overlap_start = max(previous.window_start_ts, curr_start_ts)
    overlap_end = min(previous.window_end_ts, curr_end_ts)

    if overlap_end <= overlap_start:
        return False

    prev_in_overlap = sorted(
        (ev for ev in previous.events if ev.overlaps(overlap_start, overlap_end)),
        key=lambda ev: ev.sort_key(),
    )
    curr_in_overlap = sorted(
        (
            fp
            for ev in current.events
            if (fp := EventFingerprint.from_event(ev)).overlaps(overlap_start, overlap_end)
        ),
        key=lambda ev: ev.sort_key(),
    )
    return prev_in_overlap != curr_in_overlap


class CalendarSnapshotStore:
    """JSON-backed persistence for the last synced two-week calendar snapshot."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> CalendarSnapshot | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

        if not isinstance(data, dict):
            return None
        try:
            events = [
                EventFingerprint(
                    event_id=str(item["event_id"]),
                    title=str(item["title"]),
                    start_ts=int(item["start_ts"]),
                    end_ts=int(item["end_ts"]),
                    is_all_day=bool(item["is_all_day"]),
                    location=item.get("location"),
                    description=item.get("description"),
                )
                for item in data.get("events", [])
            ]
            return CalendarSnapshot(
                source=str(data["source"]),
                window_start_ts=int(data["window_start_ts"]),
                window_end_ts=int(data["window_end_ts"]),
                events=events,
            )
        except (KeyError, TypeError, ValueError):
            return None

    def save(self, schedule: CachedSchedule) -> CalendarSnapshot:
        snapshot = CalendarSnapshot(
            source=schedule.source,
            window_start_ts=int(schedule.this_week_start.timestamp()),
            window_end_ts=int(schedule.next_week_end.timestamp()),
            events=[EventFingerprint.from_event(ev) for ev in schedule.events],
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": snapshot.source,
            "window_start_ts": snapshot.window_start_ts,
            "window_end_ts": snapshot.window_end_ts,
            "events": [
                {
                    "event_id": ev.event_id,
                    "title": ev.title,
                    "start_ts": ev.start_ts,
                    "end_ts": ev.end_ts,
                    "is_all_day": ev.is_all_day,
                    "location": ev.location,
                    "description": ev.description,
                }
                for ev in snapshot.events
            ],
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return snapshot
