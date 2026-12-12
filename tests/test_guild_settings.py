"""Tests for per-guild persistent settings."""

from __future__ import annotations

from pathlib import Path

from src.guild_settings import (
    DEFAULT_DISPLAY_TIMEZONES,
    DEFAULT_REMINDER_TIMEZONE,
    GuildSettingsStore,
)


def test_guild_settings_defaults(tmp_path: Path) -> None:
    store = GuildSettingsStore(tmp_path / "guild_settings.json")
    settings = store.get(12345)

    assert settings.guild_id == 12345
    assert settings.channel_id is None
    assert settings.dm_user_id is None
    assert settings.has_reminder_schedule is False
    assert settings.reminder_timezone == DEFAULT_REMINDER_TIMEZONE
    assert settings.reminder_summary == "Not configured (disabled)"
    assert DEFAULT_DISPLAY_TIMEZONES == ["Asia/Tokyo", "America/New_York"]


def test_guild_settings_persistence(tmp_path: Path) -> None:
    path = tmp_path / "data" / "guild_settings.json"
    store = GuildSettingsStore(path)

    store.set_channel(100, 999)
    store.set_reminder(
        100,
        day=0,
        hour=10,
        minute=30,
        timezone_name="America/New_York",
        dm_user_id=777888,
    )
    store.mark_sent(100, "2026-12-14T10:30:00-05:00")

    reloaded = GuildSettingsStore(path)
    s100 = reloaded.get(100)
    assert s100.channel_id == 999
    assert s100.has_reminder_schedule is True
    assert s100.reminder_day == 0
    assert s100.reminder_hour == 10
    assert s100.reminder_minute == 30
    assert s100.reminder_timezone == "America/New_York"
    assert s100.dm_user_id == 777888
    assert s100.last_sent_slot == "2026-12-14T10:30:00-05:00"

    reloaded.clear_reminder(100)
    assert reloaded.get(100).has_reminder_schedule is False
    assert reloaded.get(100).dm_user_id is None
    assert reloaded.get(100).last_sent_slot is None
