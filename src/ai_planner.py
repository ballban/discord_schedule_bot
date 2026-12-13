"""Gemini AI planner for natural-language Google Calendar edits."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp

from src.calendar_client import (
    DEFAULT_EVENT_TIMEZONE,
    CalendarEvent,
    get_two_week_bounds,
)

ActionType = Literal["create", "update", "delete", "clarify"]
EditScope = Literal["single", "series"]

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
RRULE_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
RETRYABLE_STATUS_CODE = 503
DEFAULT_RETRY_DELAY_SECONDS = 3.0
DEFAULT_MAX_RETRIES = 2

logger = logging.getLogger(__name__)


class AIPlannerError(RuntimeError):
    """Raised when Gemini returns an invalid or unparseable calendar plan."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _is_503_error(exc: AIPlannerError) -> bool:
    if exc.status_code is not None:
        return exc.status_code == RETRYABLE_STATUS_CODE
    return f"Gemini API error ({RETRYABLE_STATUS_CODE}):" in str(exc)


@dataclass(frozen=True, slots=True)
class CalendarActionPlan:
    """Validated action proposed by Gemini for user confirmation."""

    action: ActionType
    summary_reason: str
    scope: EditScope = "single"
    target_event: CalendarEvent | None = None
    title: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    location: str | None = None
    description: str | None = None
    event_timezone: str | None = None
    recurrence_rrule: str | None = None


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _resolve_input_timezone(value: Any, default_timezone: ZoneInfo) -> ZoneInfo:
    if value is None or not isinstance(value, str) or not value.strip():
        return default_timezone
    tz_name = value.strip()
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise AIPlannerError(f"Invalid input_timezone: {tz_name!r}") from exc


def _parse_iso_datetime(value: Any, input_tz: ZoneInfo) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AIPlannerError(f"Expected ISO datetime string, got: {value!r}")
    raw = value.strip()
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=input_tz)
    # Guard against LLMs appending 'Z' to wall-clock times when input_timezone is non-UTC.
    if (raw.endswith("Z") or raw.endswith("z")) and input_tz.key != "UTC":
        return dt.replace(tzinfo=input_tz)
    return dt


def _normalize_rrule(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AIPlannerError(f"Invalid recurrence_rrule: {value!r}")
    rrule = value.strip().upper()
    if not rrule:
        return None
    if not rrule.startswith("RRULE:"):
        rrule = f"RRULE:{rrule}"
    if "FREQ=" not in rrule:
        raise AIPlannerError(f"Invalid RRULE (missing FREQ=): {rrule!r}")
    return rrule


def _parse_optional_minutes(
    value: Any,
    field_name: str,
    *,
    allow_zero: bool = True,
) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise AIPlannerError(f"Invalid {field_name}: {value!r}")
    if isinstance(value, int):
        minutes = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise AIPlannerError(f"{field_name} must be a whole number of minutes, got: {value!r}")
        minutes = int(value)
    elif isinstance(value, str) and value.strip():
        try:
            minutes = int(value.strip())
        except ValueError as exc:
            raise AIPlannerError(f"Invalid {field_name}: {value!r}") from exc
    else:
        raise AIPlannerError(f"Invalid {field_name}: {value!r}")

    if minutes == 0 and allow_zero:
        return None
    return minutes


def _align_weekly_rrule(rrule: str | None, start_ny: datetime) -> str | None:
    """Align a single-day weekly RRULE's BYDAY to the event's weekday in America/New_York."""
    if rrule is None:
        return None
    body = rrule[len("RRULE:") :]
    parts = [p for p in body.split(";") if p]
    kv_pairs: list[tuple[str, str]] = []
    freq = None
    for part in parts:
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        if key == "FREQ":
            freq = val
        kv_pairs.append((key, val))

    if freq == "WEEKLY":
        ny_day = RRULE_WEEKDAYS[start_ny.weekday()]
        updated: list[str] = []
        for key, val in kv_pairs:
            if key == "BYDAY" and "," not in val:
                updated.append(f"BYDAY={ny_day}")
            else:
                updated.append(f"{key}={val}")
        return "RRULE:" + ";".join(updated)

    return rrule


def parse_action_plan(
    raw_text: str,
    events: list[CalendarEvent],
    default_timezone: ZoneInfo,
) -> CalendarActionPlan:
    """Parse and validate Gemini JSON output against known calendar events."""
    try:
        payload = json.loads(_strip_code_fences(raw_text))
    except json.JSONDecodeError as exc:
        raise AIPlannerError(f"AI returned invalid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise AIPlannerError("AI response must be a JSON object")

    action = payload.get("action")
    if action not in {"create", "update", "delete", "clarify"}:
        raise AIPlannerError(f"Unsupported AI action: {action!r}")

    reason = str(payload.get("summary_reason") or "").strip() or "Proposed calendar change."
    if action == "clarify":
        return CalendarActionPlan(action="clarify", summary_reason=reason)

    raw_scope = payload.get("scope") or "single"
    scope: EditScope = "series" if raw_scope == "series" else "single"

    events_by_id = {ev.event_id: ev for ev in events if ev.event_id}
    target_id = payload.get("target_event_id")
    target_event: CalendarEvent | None = None

    if action in {"update", "delete"}:
        if not isinstance(target_id, str) or target_id not in events_by_id:
            return CalendarActionPlan(
                action="clarify",
                summary_reason=(
                    "Could not uniquely match the target event in this week or next week. "
                    "Please specify the exact event name or date."
                ),
            )
        target_event = events_by_id[target_id]

    if action == "delete":
        return CalendarActionPlan(
            action="delete",
            summary_reason=reason,
            scope=scope,
            target_event=target_event,
        )

    title_raw = payload.get("title")
    title = str(title_raw).strip() if isinstance(title_raw, str) and title_raw.strip() else None
    recurrence_rrule = _normalize_rrule(payload.get("recurrence_rrule"))

    input_tz = _resolve_input_timezone(payload.get("input_timezone"), default_timezone)
    ny_tz = ZoneInfo(DEFAULT_EVENT_TIMEZONE)
    start_dt = _parse_iso_datetime(payload.get("start"), input_tz)
    end_dt = _parse_iso_datetime(payload.get("end"), input_tz)
    shift_minutes = _parse_optional_minutes(payload.get("shift_minutes"), "shift_minutes")
    duration_minutes = _parse_optional_minutes(
        payload.get("duration_minutes"),
        "duration_minutes",
        allow_zero=False,
    )
    if duration_minutes is not None and duration_minutes <= 0:
        raise AIPlannerError(f"duration_minutes must be positive, got: {duration_minutes}")
    duration_delta_minutes = _parse_optional_minutes(
        payload.get("duration_delta_minutes"),
        "duration_delta_minutes",
    )
    location_raw = payload.get("location")
    location = str(location_raw).strip() if isinstance(location_raw, str) and location_raw.strip() else None
    desc_raw = payload.get("description")
    description = str(desc_raw).strip() if isinstance(desc_raw, str) and desc_raw.strip() else None

    if action == "create":
        if not title or start_dt is None:
            return CalendarActionPlan(
                action="clarify",
                summary_reason="Creating an event requires both a title and a start date/time.",
            )
        if end_dt is None:
            end_dt = start_dt + timedelta(minutes=duration_minutes or 60)
        if end_dt <= start_dt:
            raise AIPlannerError("Event end time must be after start time")
        ny_start = start_dt.astimezone(ny_tz)
        ny_end = end_dt.astimezone(ny_tz)
        return CalendarActionPlan(
            action="create",
            summary_reason=reason,
            scope=scope,
            title=title,
            start=ny_start,
            end=ny_end,
            location=location,
            description=description,
            event_timezone=DEFAULT_EVENT_TIMEZONE,
            recurrence_rrule=_align_weekly_rrule(recurrence_rrule, ny_start),
        )

    # action == "update"
    assert target_event is not None
    if duration_minutes is not None:
        if shift_minutes is not None:
            start_dt = target_event.start + timedelta(minutes=shift_minutes)
        elif start_dt is None:
            start_dt = target_event.start
        end_dt = start_dt + timedelta(minutes=duration_minutes)
    elif shift_minutes is not None or duration_delta_minutes is not None:
        shift_delta = timedelta(minutes=shift_minutes or 0)
        duration_delta = timedelta(minutes=duration_delta_minutes or 0)
        start_dt = target_event.start + shift_delta
        end_dt = target_event.end + shift_delta + duration_delta
    elif start_dt is not None and end_dt is None:
        duration = target_event.end - target_event.start
        if duration <= timedelta(0):
            duration = timedelta(hours=1)
        end_dt = start_dt + duration
    elif end_dt is not None and start_dt is None:
        start_dt = target_event.start

    if start_dt is not None:
        start_dt = start_dt.astimezone(ny_tz)
    if end_dt is not None:
        end_dt = end_dt.astimezone(ny_tz)

    if start_dt is not None and end_dt is not None and end_dt <= start_dt:
        raise AIPlannerError("Updated event end time must be after start time")

    if all(
        v is None
        for v in (title, start_dt, end_dt, location, description, recurrence_rrule)
    ):
        return CalendarActionPlan(
            action="clarify",
            summary_reason="No fields to update were identified. Please clarify what you want to change.",
        )

    effective_tz = (
        DEFAULT_EVENT_TIMEZONE
        if (start_dt is not None or end_dt is not None or recurrence_rrule is not None)
        else None
    )

    aligned_rrule = _align_weekly_rrule(
        recurrence_rrule,
        start_dt if start_dt is not None else target_event.start.astimezone(ny_tz),
    )

    return CalendarActionPlan(
        action="update",
        summary_reason=reason,
        scope=scope,
        target_event=target_event,
        title=title,
        start=start_dt,
        end=end_dt,
        location=location,
        description=description,
        event_timezone=effective_tz,
        recurrence_rrule=aligned_rrule,
    )


async def _default_gemini_request(
    url: str,
    api_key: str,
    body: dict[str, Any],
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.post(url, json=body) as response:
            raw_body = await response.text()
            try:
                data = json.loads(raw_body) if raw_body else {}
            except json.JSONDecodeError:
                data = None
            if response.status >= 400:
                if isinstance(data, dict):
                    msg = data.get("error", {}).get("message", raw_body)
                else:
                    msg = raw_body or response.reason or "Unknown error"
                raise AIPlannerError(
                    f"Gemini API error ({response.status}): {msg}",
                    status_code=response.status,
                )
            if not isinstance(data, dict):
                raise AIPlannerError("Gemini API returned a non-JSON response")
            return data


class GeminiCalendarPlanner:
    """Uses Google Gemini API to convert natural-language requests into CalendarActionPlan."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        requester: Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self._requester = requester or _default_gemini_request
        self.max_retries = max(0, max_retries)
        self.retry_delay_seconds = max(0.0, retry_delay_seconds)
        self._sleep = sleep or asyncio.sleep

    def _build_system_instruction(
        self,
        now: datetime,
        default_timezone: ZoneInfo,
        events: list[CalendarEvent],
    ) -> str:
        local_now = now.astimezone(default_timezone)
        this_start, this_end, next_start, next_end = get_two_week_bounds(local_now)

        serialized_events = []
        for ev in events:
            ev_local = ev.start.astimezone(default_timezone)
            week_label = (
                "this_week"
                if ev.start < this_end
                else ("next_week" if ev.start < next_end else "other")
            )
            serialized_events.append(
                {
                    "event_id": ev.event_id,
                    "title": ev.title,
                    "week": week_label,
                    "weekday": ev_local.strftime("%A"),
                    "start": ev_local.isoformat(),
                    "end": ev.end.astimezone(default_timezone).isoformat(),
                    "is_recurring": ev.recurring_event_id is not None,
                    "is_all_day": ev.is_all_day,
                    "location": ev.location,
                }
            )

        this_sun = (this_end - timedelta(days=1)).strftime("%Y-%m-%d")
        next_sun = (next_end - timedelta(days=1)).strftime("%Y-%m-%d")
        ny_now = now.astimezone(ZoneInfo(DEFAULT_EVENT_TIMEZONE))
        ny_now_line = (
            f"Current datetime ({DEFAULT_EVENT_TIMEZONE}): {ny_now.strftime('%A')}, {ny_now.isoformat()}\n"
            if default_timezone.key != DEFAULT_EVENT_TIMEZONE
            else ""
        )

        return (
            "You are an expert Google Calendar scheduling assistant for a Discord study group.\n"
            "Convert the user's request (in Chinese, English, or Japanese) into ONE JSON object.\n\n"
            f"Current datetime ({default_timezone.key}): {local_now.strftime('%A')}, {local_now.isoformat()}\n"
            f"{ny_now_line}"
            f"this_week (Mon-Sun): {this_start:%Y-%m-%d} to {this_sun}\n"
            f"next_week (Mon-Sun): {next_start:%Y-%m-%d} to {next_sun}\n"
            f"Known events (all start/end below are in {default_timezone.key}):\n"
            f"{json.dumps(serialized_events, ensure_ascii=False)}\n\n"
            "Output ONLY a JSON object matching this schema:\n"
            "{\n"
            '  "action": "create" | "update" | "delete" | "clarify",\n'
            '  "scope": "single" | "series",\n'
            '  "summary_reason": "Concise English explanation of the change or clarification question",\n'
            '  "target_event_id": "Exact event_id from known events (required for update/delete, else null)",\n'
            '  "title": "New/updated title, or null",\n'
            '  "input_timezone": "IANA timezone of start/end wall-clock time (e.g. Asia/Tokyo or America/New_York), or null",\n'
            '  "start": "Local wall-clock ISO-8601 datetime WITHOUT offset or Z (e.g. 2026-12-13T15:00:00), or null",\n'
            '  "end": "Local wall-clock ISO-8601 datetime WITHOUT offset or Z (e.g. 2026-12-13T16:00:00), or null",\n'
            '  "shift_minutes": "Integer minutes to shift BOTH start and end together keeping duration unchanged (e.g. 60 for 1h later, -30 for 30m earlier); when set, keep start/end/input_timezone null, else null",\n'
            '  "duration_minutes": "Positive integer target total length in minutes (e.g. 60 to make the event 1 hour long, keeping start unless shifted/set); keep end and duration_delta_minutes null when set, else null",\n'
            '  "duration_delta_minutes": "Integer minutes to change ONLY the event duration relative to current length (e.g. -30 to shorten by 30m, 60 to extend by 1h); when set, keep start/end/input_timezone/duration_minutes null, else null",\n'
            '  "recurrence_rrule": "RFC 5545 RRULE string when explicitly recurring, else null",\n'
            '  "location": "New/updated location, or null",\n'
            '  "description": "New/updated description, or null"\n'
            "}\n\n"
            "Critical rules:\n"
            "1. WEEKDAY & WEEK MATCHING: Always check `Current datetime` weekday and each event's `week` and `weekday`. "
            "If today is Sunday 2026-12-13, 'this Sunday / 这周日' means 2026-12-13 (this_week), NOT 2026-12-20 (next_week).\n"
            "2. EVENT MATCHING: If the user mentions part of a title (e.g., 'test活动'), match that specific event instead of asking about unrelated events.\n"
            "3. ONE-TIME vs RECURRING (STRICT): Set `recurrence_rrule` to `null` by default. ONLY set `recurrence_rrule` "
            "(e.g. 'RRULE:FREQ=WEEKLY;BYDAY=SU') when the user explicitly requests repetition ('every week', 'weekly', '每周', '每周日', 'make it weekly'). "
            "If the user refers to a single date/week (e.g. 'this Sunday / 这周日', 're-add this Sunday's deleted event'), keep `recurrence_rrule` as `null`. "
            "For recurring creation, start on the earliest upcoming occurrence >= `Current datetime` (e.g. at Sunday 02:27, Sunday 13:00 is TODAY, not next week) unless the user says 'starting next week'.\n"
            "4. RELATIVE SHIFTS vs DURATION CHANGES vs WALL-CLOCK TIME (NO MATH, NO Z): "
            "Distinguish shifting the whole event from setting or adjusting its length: "
            "(a) Moving BOTH start and end together (e.g., 'delay by 1 hour / 往后延1小时', '30 minutes earlier / 提前30分钟'): "
            "set `shift_minutes` (e.g., `60` or `-30`) and keep `duration_delta_minutes=null`. "
            "(b) Setting a SPECIFIC total length (e.g., 'change length to 1 hour / 改成1小时', 'make it 90 minutes long'): "
            "set `duration_minutes` (e.g., `60` or `90`) and keep `end=null` and `duration_delta_minutes=null` — do NOT subtract durations yourself. "
            "(c) Adjusting length RELATIVE to current duration (e.g., 'shorten by 30 minutes / 缩短半小时', 'extend by 1 hour / 延长1小时'): "
            "set `duration_delta_minutes` (e.g., `-30` or `60`) and keep `shift_minutes=null` and `duration_minutes=null`. "
            "(d) If moving start while keeping end fixed (e.g., 'start 30m later, end unchanged'), set `shift_minutes=30` and `duration_delta_minutes=-30`. "
            "Whenever `shift_minutes` or `duration_delta_minutes` is set (or `duration_minutes` without a new clock start), leave `start`, `end`, and `input_timezone` as `null`. "
            "For absolute times (`create` or moving to a specific clock time): never convert timezones yourself and never append `Z` or UTC offsets. "
            f"`input_timezone` depends ONLY on the user's instruction: if the user does not explicitly name a timezone, set `input_timezone` to `{default_timezone.key}` "
            "and write their spoken wall-clock time directly in `start`/`end` (e.g. 3pm -> `2026-12-13T15:00:00`). "
            "If the user explicitly names a timezone (e.g. 'New York time 3pm / 纽约时间下午3点'), set `input_timezone` to that IANA timezone "
            "(e.g. `America/New_York`) and write `2026-12-13T15:00:00` (using the date in that timezone if they say today/tomorrow). "
            "Python handles DST and converts everything to `America/New_York`.\n"
            "5. SINGLE vs SERIES: For recurring events (`is_recurring=true`), use `scope='single'` when cancelling/moving just this week's instance, "
            "and `scope='series'` when changing or deleting the entire weekly series.\n"
            "6. Never invent an event_id. Only set fields that are being created or changed; keep unchanged fields null."
        )

    async def _request_with_retry(
        self,
        url: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        for attempt in range(self.max_retries + 1):
            try:
                return await self._requester(url, self.api_key, body)
            except AIPlannerError as exc:
                if not _is_503_error(exc) or attempt >= self.max_retries:
                    raise
                logger.warning(
                    "Gemini API returned 503 (attempt %d/%d); retrying in %.1fs: %s",
                    attempt + 1,
                    self.max_retries + 1,
                    self.retry_delay_seconds,
                    exc,
                )
                await self._sleep(self.retry_delay_seconds)
        raise AssertionError("Unreachable")

    async def plan(
        self,
        instruction: str,
        events: list[CalendarEvent],
        now: datetime,
        default_timezone: ZoneInfo,
    ) -> CalendarActionPlan:
        url = f"{GEMINI_API_BASE}/{self.model}:generateContent"
        body = {
            "systemInstruction": {
                "parts": [
                    {"text": self._build_system_instruction(now, default_timezone, events)}
                ]
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": instruction}],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        response_data = await self._request_with_retry(url, body)
        candidates = response_data.get("candidates") or []
        if not candidates:
            raise AIPlannerError("Gemini returned no candidate responses")

        parts = candidates[0].get("content", {}).get("parts") or []
        raw_text = "".join(str(p.get("text", "")) for p in parts).strip()
        if not raw_text:
            raise AIPlannerError("Gemini returned an empty response")

        return parse_action_plan(raw_text, events, default_timezone)
