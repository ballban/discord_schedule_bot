"""Discord Embed formatting for study session schedules."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

import discord

from src.calendar_client import CalendarEvent

WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
HTML_TAG_RE = re.compile(r"<[^>]+>")

TIMEZONE_LABELS: dict[str, str] = {
    "Asia/Tokyo": "🇯🇵 Tokyo",
    "America/Los_Angeles": "🇺🇸 US Pacific",
    "America/New_York": "🇺🇸 US Eastern",
    "America/Chicago": "🇺🇸 US Central",
    "America/Denver": "🇺🇸 US Mountain",
    "UTC": "🌐 UTC",
}


def _clean_description(text: str, max_length: int = 160) -> str:
    """Strip simple HTML tags from calendar descriptions and truncate cleanly."""
    unescaped = html.unescape(text)
    stripped = HTML_TAG_RE.sub(" ", unescaped)
    normalized = " ".join(stripped.split())
    if len(normalized) <= max_length:
        return normalized
    return normalized[: max_length - 1].rstrip() + "..."


def _format_dt_in_tz(dt: datetime, tz: ZoneInfo) -> str:
    local = dt.astimezone(tz)
    weekday = WEEKDAY_NAMES[local.weekday()]
    tz_abbr = local.tzname() or tz.key
    return f"{local:%m/%d} ({weekday}) {local:%H:%M} {tz_abbr}"


def _format_event_time_lines(
    event: CalendarEvent,
    display_timezones: list[ZoneInfo],
) -> list[str]:
    if event.is_all_day:
        start_date = event.start.date()
        # iCal all-day DTEND is exclusive.
        inclusive_end = (event.end - timedelta(days=1)).date()
        weekday = WEEKDAY_NAMES[start_date.weekday()]
        if inclusive_end > start_date:
            end_weekday = WEEKDAY_NAMES[inclusive_end.weekday()]
            return [
                f"🗓️ `{start_date:%m/%d} ({weekday})` - `{inclusive_end:%m/%d} ({end_weekday})` (All Day)"
            ]
        return [f"🗓️ `{start_date:%m/%d} ({weekday})` (All Day)"]

    start_unix = int(event.start.timestamp())
    end_unix = int(event.end.timestamp())
    lines = [
        f"🕒 <t:{start_unix}:F> - <t:{end_unix}:t> (<t:{start_unix}:R>)",
    ]

    for tz in display_timezones:
        label = TIMEZONE_LABELS.get(tz.key, f"🌐 {tz.key}")
        start_local = event.start.astimezone(tz)
        end_local = event.end.astimezone(tz)
        start_str = _format_dt_in_tz(event.start, tz)
        if start_local.date() == end_local.date():
            lines.append(f"• {label}: `{start_str} - {end_local:%H:%M}`")
        else:
            end_str = _format_dt_in_tz(event.end, tz)
            lines.append(f"• {label}: `{start_str} - {end_str}`")

    return lines


def build_schedule_embed(
    events: list[CalendarEvent],
    window_start: datetime,
    window_end: datetime,
    local_tz: tzinfo,
    display_timezones: list[ZoneInfo],
    scope_label: str = "This Week",
    is_scheduled: bool = True,
    announcement_prefix: str | None = None,
    calendar_web_url: str | None = None,
) -> discord.Embed:
    """Create a rich Discord Embed summarizing study sessions in [window_start, window_end)."""
    start_local = window_start.astimezone(local_tz)
    inclusive_end_local = (window_end - timedelta(seconds=1)).astimezone(local_tz)
    range_text = f"{start_local:%m/%d} - {inclusive_end_local:%m/%d}"
    source_line = (
        f"Synced from [Google Calendar]({calendar_web_url})"
        if calendar_web_url
        else "Synced from Google Calendar"
    )

    if not events:
        empty_header = f"{announcement_prefix}\n" if announcement_prefix else ""
        embed = discord.Embed(
            title=f"📅 {scope_label}'s Study Sessions (None Scheduled)",
            url=calendar_web_url,
            description=(
                f"{empty_header}"
                f"No study sessions are scheduled for **{scope_label.lower()}** (`{range_text}`).\n"
                "If a session was expected, it has been cancelled or skipped on the calendar.\n"
                f"{source_line}"
            ),
            color=discord.Color.light_grey(),
            timestamp=datetime.now(local_tz),
        )
        return embed

    prefix = announcement_prefix or (
        "📢 **Weekly Study Session Reminder**" if is_scheduled else "📋 **Study Session Schedule**"
    )
    session_word = "session" if len(events) == 1 else "sessions"
    embed = discord.Embed(
        title=f"📅 {scope_label}'s Study Sessions ({len(events)} {session_word})",
        url=calendar_web_url,
        description=(
            f"{prefix} | Range: `{range_text}`\n"
            "💡 The first timestamp automatically converts to **your local device timezone**.\n"
            f"{source_line}"
        ),
        color=discord.Color.blurple(),
        timestamp=datetime.now(local_tz),
    )

    max_fields = 25
    for idx, event in enumerate(events[:max_fields], start=1):
        lines = _format_event_time_lines(event, display_timezones)
        if event.location:
            lines.append(f"📍 Location/Link: {event.location}")
        if event.description:
            lines.append(f"📝 Notes: {_clean_description(event.description)}")

        embed.add_field(
            name=f"{idx}. {event.title}",
            value="\n".join(lines),
            inline=False,
        )

    if len(events) > max_fields:
        embed.add_field(
            name="Note",
            value=f"{len(events) - max_fields} more events are not shown. Check the calendar for details.",
            inline=False,
        )

    return embed
