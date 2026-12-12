"""Persistent per-Discord-server (guild) settings storage."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from src.config import WEEKDAY_LABELS

DEFAULT_REMINDER_TIMEZONE = "Asia/Tokyo"
DEFAULT_DISPLAY_TIMEZONES = ["Asia/Tokyo", "America/New_York"]


@dataclass(slots=True)
class GuildSettings:
    """Configuration specific to a single Discord server."""

    guild_id: int
    channel_id: int | None = None
    reminder_day: int | None = None
    reminder_hour: int | None = None
    reminder_minute: int | None = None
    reminder_timezone: str = DEFAULT_REMINDER_TIMEZONE
    dm_user_id: int | None = None
    last_sent_slot: str | None = None

    @property
    def has_reminder_schedule(self) -> bool:
        """Return True only if a weekly reminder day and time have been configured."""
        return (
            self.reminder_day is not None
            and self.reminder_hour is not None
            and self.reminder_minute is not None
        )

    @property
    def reminder_summary(self) -> str:
        """Human-readable summary of the server's weekly reminder rule."""
        if not self.has_reminder_schedule:
            return "Not configured (disabled)"
        assert self.reminder_day is not None
        assert self.reminder_hour is not None
        assert self.reminder_minute is not None
        day_label = WEEKDAY_LABELS.get(self.reminder_day, str(self.reminder_day))
        target = f"DM <@{self.dm_user_id}>" if self.dm_user_id is not None else "Channel"
        return (
            f"Every {day_label} at {self.reminder_hour:02d}:{self.reminder_minute:02d} "
            f"({self.reminder_timezone}) -> {target}"
        )


class GuildSettingsStore:
    """JSON-backed store for per-guild settings."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._cache: dict[int, GuildSettings] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            self._cache = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._cache = {}
            return

        loaded: dict[int, GuildSettings] = {}
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            guild_id = int(key)
            loaded[guild_id] = GuildSettings(
                guild_id=guild_id,
                channel_id=item.get("channel_id"),
                reminder_day=item.get("reminder_day"),
                reminder_hour=item.get("reminder_hour"),
                reminder_minute=item.get("reminder_minute"),
                reminder_timezone=str(item.get("reminder_timezone") or DEFAULT_REMINDER_TIMEZONE),
                dm_user_id=item.get("dm_user_id"),
                last_sent_slot=item.get("last_sent_slot"),
            )
        self._cache = loaded

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serializable = {str(gid): asdict(settings) for gid, settings in self._cache.items()}
        self.path.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, guild_id: int) -> GuildSettings:
        """Return settings for a guild, creating defaults in memory if absent."""
        if guild_id not in self._cache:
            return GuildSettings(guild_id=guild_id)
        return self._cache[guild_id]

    def list_all(self) -> list[GuildSettings]:
        """Return all stored guild settings."""
        return list(self._cache.values())

    def _ensure(self, guild_id: int) -> GuildSettings:
        if guild_id not in self._cache:
            self._cache[guild_id] = GuildSettings(guild_id=guild_id)
        return self._cache[guild_id]

    def set_channel(self, guild_id: int, channel_id: int) -> GuildSettings:
        settings = self._ensure(guild_id)
        settings.channel_id = channel_id
        self._save()
        return settings

    def set_reminder(
        self,
        guild_id: int,
        day: int,
        hour: int,
        minute: int,
        timezone_name: str = DEFAULT_REMINDER_TIMEZONE,
        dm_user_id: int | None = None,
    ) -> GuildSettings:
        settings = self._ensure(guild_id)
        settings.reminder_day = day
        settings.reminder_hour = hour
        settings.reminder_minute = minute
        settings.reminder_timezone = timezone_name
        settings.dm_user_id = dm_user_id
        # Clear last_sent_slot so a newly updated schedule can fire cleanly.
        settings.last_sent_slot = None
        self._save()
        return settings

    def clear_reminder(self, guild_id: int) -> GuildSettings:
        settings = self._ensure(guild_id)
        settings.reminder_day = None
        settings.reminder_hour = None
        settings.reminder_minute = None
        settings.dm_user_id = None
        settings.last_sent_slot = None
        self._save()
        return settings

    def mark_sent(self, guild_id: int, slot_key: str) -> None:
        settings = self._ensure(guild_id)
        settings.last_sent_slot = slot_key
        self._save()
