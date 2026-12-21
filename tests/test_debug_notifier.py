"""Tests for debug notifier formatting, startup log buffering, and bot debug DMs."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord

from src.bot import StudyScheduleBot
from src.calendar_client import CachedSchedule, CalendarEvent
from src.config import BotConfig
from src.debug_notifier import (
    StartupLogBuffer,
    build_error_embed,
    build_startup_log_embed,
    truncate_tail,
)

TOKYO = ZoneInfo("Asia/Tokyo")
NOW = datetime(2026, 12, 21, 14, 0, tzinfo=TOKYO)


class _FakeCalendar:
    supports_write = True
    calendar_web_url = None

    async def get_schedule(self, force_refresh: bool = False, now: datetime | None = None) -> CachedSchedule:
        return CachedSchedule(
            source="fake",
            synced_at=NOW,
            this_week_start=datetime(2026, 12, 21, 0, 0, tzinfo=TOKYO),
            this_week_end=datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO),
            next_week_start=datetime(2026, 12, 28, 0, 0, tzinfo=TOKYO),
            next_week_end=datetime(2027, 1, 4, 0, 0, tzinfo=TOKYO),
            events=[
                CalendarEvent(
                    event_id="e1",
                    title="Study Session",
                    start=datetime(2026, 12, 26, 21, 0, tzinfo=TOKYO),
                    end=datetime(2026, 12, 26, 22, 30, tzinfo=TOKYO),
                    is_all_day=False,
                )
            ],
        )


class _FakeUser:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    async def send(self, **kwargs: object) -> None:
        self.sent.append(kwargs)


def _make_config(tmp_path: Path, debug_user_id: int | None) -> BotConfig:
    return BotConfig(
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
        discord_debug_user_id=debug_user_id,
    )


def test_startup_log_buffer_captures_bounded_lines() -> None:
    buf = StartupLogBuffer(max_lines=2)
    test_logger = logging.getLogger("test_startup_log_buffer")
    test_logger.setLevel(logging.INFO)
    test_logger.propagate = False
    test_logger.addHandler(buf)
    try:
        test_logger.info("first")
        test_logger.info("second")
        test_logger.info("third")
        text = buf.get_text()
        assert "first" not in text
        assert "second" in text
        assert "third" in text
    finally:
        test_logger.removeHandler(buf)
        buf.clear()


def test_truncate_tail_and_code_block_sanitization() -> None:
    text, truncated = truncate_tail("abcdefghij", 10)
    assert text == "abcdefghij"
    assert truncated is False

    long_text = "x" * 4000
    embed = build_startup_log_embed(
        log_text=f"before ``` fence\n{long_text}",
        timestamp=NOW,
        version_label="v1.1.0 (abc1234)",
    )
    assert embed.title == "🚀 Bot Started (v1.1.0 (abc1234))"
    assert embed.description is not None
    assert "(truncated)" in embed.description
    assert embed.description.endswith("```")
    assert "`\u200b``" in embed.description or long_text[-100:] in embed.description


def test_build_error_embed_attaches_full_traceback_when_truncated() -> None:
    try:
        raise RuntimeError("boom " + ("z" * 4200))
    except RuntimeError as exc:
        embed, full_tb = build_error_embed(
            context="Command /ai",
            exc=exc,
            timestamp=NOW,
            extra="Guild: 12345",
            suppressed_count=3,
        )

    assert embed.title == "🚨 Bot Error: Command /ai"
    assert full_tb is not None
    assert "RuntimeError: boom" in full_tb
    assert embed.footer.text is not None
    assert "3 identical error(s)" in embed.footer.text
    field_names = [f.name for f in embed.fields]
    assert "Error Type" in field_names
    assert "Message" in field_names
    assert "Details" in field_names


def test_on_ready_sends_startup_logs_and_status_once(tmp_path: Path) -> None:
    buf = StartupLogBuffer(max_lines=20)
    root_logger = logging.getLogger()
    root_logger.addHandler(buf)
    buf.emit(
        logging.LogRecord(
            name="main",
            level=logging.INFO,
            pathname="main.py",
            lineno=1,
            msg="Starting discord_schedule_bot v1.1.0",
            args=(),
            exc_info=None,
        )
    )

    fake_user = _FakeUser()
    bot = StudyScheduleBot(
        config=_make_config(tmp_path, debug_user_id=999888777),
        calendar_client=_FakeCalendar(),  # type: ignore[arg-type]
        startup_log_buffer=buf,
    )
    bot.settings_store.set_channel(123, 456)
    bot.settings_store.set_reminder(123, day=5, hour=20, minute=0, timezone_name="Asia/Tokyo")

    async def _resolve(user_id: int) -> _FakeUser:
        assert user_id == 999888777
        return fake_user

    bot._resolve_dm_user = _resolve  # type: ignore[method-assign]

    async def _run() -> None:
        await bot.on_ready()
        await bot.on_ready()  # Second reconnect should not resend startup report

    try:
        asyncio.run(_run())
    finally:
        root_logger.removeHandler(buf)

    assert len(fake_user.sent) == 2
    log_embed = fake_user.sent[0]["embed"]
    status_embed = fake_user.sent[1]["embed"]
    assert isinstance(log_embed, discord.Embed)
    assert isinstance(status_embed, discord.Embed)
    assert "Starting discord_schedule_bot v1.1.0" in (log_embed.description or "")
    assert status_embed.title == "🤖 Schedule Bot Status"
    status_fields = {f.name: f.value for f in status_embed.fields}
    assert status_fields["Debug Notifications"] == "DM <@999888777>"
    assert "123" in (status_fields["Configured Reminders"] or "")
    assert buf not in root_logger.handlers


def test_guild_bot_status_embed_does_not_expose_debug_user_id(tmp_path: Path) -> None:
    bot = StudyScheduleBot(
        config=_make_config(tmp_path, debug_user_id=999888777),
        calendar_client=_FakeCalendar(),  # type: ignore[arg-type]
    )

    async def _run() -> discord.Embed:
        return await bot.build_status_embed(guild_id=123)

    embed = asyncio.run(_run())
    serialized = str(embed.to_dict())
    assert "999888777" not in serialized


def test_report_error_respects_cooldown_and_swallows_delivery_failure(tmp_path: Path) -> None:
    fake_user = _FakeUser()
    bot = StudyScheduleBot(
        config=_make_config(tmp_path, debug_user_id=999888777),
        calendar_client=_FakeCalendar(),  # type: ignore[arg-type]
        error_cooldown_seconds=300.0,
    )

    async def _resolve(user_id: int) -> _FakeUser:
        return fake_user

    bot._resolve_dm_user = _resolve  # type: ignore[method-assign]

    async def _run() -> None:
        first = await bot.report_error("daily_sync_loop", ValueError("oops"), extra="detail")
        second = await bot.report_error("daily_sync_loop", ValueError("oops"), extra="detail")
        third = await bot.report_error("daily_sync_loop", ValueError("different"), extra="detail")
        assert first is True
        assert second is False
        assert third is True

        # Ensure delivery failures are swallowed cleanly without raising
        async def _broken_resolve(user_id: int) -> SimpleNamespace:
            raise RuntimeError("DM blocked")

        bot._resolve_dm_user = _broken_resolve  # type: ignore[method-assign]
        fourth = await bot.report_error("weekly_reminder_loop", RuntimeError("fail"))
        assert fourth is False

    asyncio.run(_run())
    assert len(fake_user.sent) == 2


def test_report_error_noop_when_debug_user_not_configured(tmp_path: Path) -> None:
    bot = StudyScheduleBot(
        config=_make_config(tmp_path, debug_user_id=None),
        calendar_client=_FakeCalendar(),  # type: ignore[arg-type]
    )

    async def _run() -> tuple[bool, bool]:
        return (
            await bot.send_startup_debug_report(),
            await bot.report_error("daily_sync_loop", RuntimeError("ignored")),
        )

    assert asyncio.run(_run()) == (False, False)
