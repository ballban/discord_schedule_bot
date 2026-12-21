"""Discord bot with per-server settings, daily sync, and Gemini AI calendar edits."""

from __future__ import annotations

import asyncio
import io
import logging
import sys
import time
from datetime import datetime, timedelta
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands

from src.ai_planner import CalendarActionPlan, GeminiCalendarPlanner
from src.calendar_client import (
    CalendarBackend,
    CalendarEvent,
    CalendarSnapshotStore,
    CachedSchedule,
    DEFAULT_WEEK_TIMEZONE,
    get_local_timezone,
    has_overlapping_changes,
)
from src.config import BotConfig, WEEKDAY_LABELS, parse_reminder_time
from src.debug_notifier import (
    StartupLogBuffer,
    build_error_embed,
    build_startup_log_embed,
)
from src.formatter import build_schedule_embed
from src.guild_settings import (
    DEFAULT_DISPLAY_TIMEZONES,
    DEFAULT_REMINDER_TIMEZONE,
    GuildSettings,
    GuildSettingsStore,
)
from src.scheduler import next_weekly_run
from src.version import VersionInfo, get_version_info

logger = logging.getLogger(__name__)

WEEKDAY_OR_OFF_CHOICES = [
    app_commands.Choice(name="Off (Disable)", value=-1),
    app_commands.Choice(name="Monday", value=0),
    app_commands.Choice(name="Tuesday", value=1),
    app_commands.Choice(name="Wednesday", value=2),
    app_commands.Choice(name="Thursday", value=3),
    app_commands.Choice(name="Friday", value=4),
    app_commands.Choice(name="Saturday", value=5),
    app_commands.Choice(name="Sunday", value=6),
]

COMMON_TIMEZONES = [
    "Asia/Tokyo",
    "America/New_York",
    "America/Los_Angeles",
    "America/Chicago",
    "America/Denver",
    "UTC",
]

DISPLAY_TIMEZONES = [ZoneInfo(tz) for tz in DEFAULT_DISPLAY_TIMEZONES]


def _starts_in_window(start: datetime, win_start: datetime, win_end: datetime) -> bool:
    return win_start <= start < win_end


def plan_affects_this_week(
    plan: CalendarActionPlan,
    pre_events: list[CalendarEvent],
    this_week_start: datetime,
    this_week_end: datetime,
) -> bool:
    """Return True if an AI calendar edit affects any event starting in [this_week_start, this_week_end)."""
    if plan.action == "create":
        assert plan.start is not None
        return _starts_in_window(plan.start, this_week_start, this_week_end)

    if plan.action in {"delete", "update"} and plan.target_event is not None:
        ev = plan.target_event
        if _starts_in_window(ev.start, this_week_start, this_week_end):
            return True
        if plan.scope == "series" and ev.recurring_event_id:
            if any(
                e.recurring_event_id == ev.recurring_event_id
                and _starts_in_window(e.start, this_week_start, this_week_end)
                for e in pre_events
            ):
                return True
        if plan.action == "update":
            new_start = plan.start or ev.start
            if _starts_in_window(new_start, this_week_start, this_week_end):
                return True

    return False


def _format_event_window(start: datetime, end: datetime) -> str:
    start_unix = int(start.timestamp())
    end_unix = int(end.timestamp())
    tokyo = start.astimezone(ZoneInfo("Asia/Tokyo"))
    tokyo_end = end.astimezone(ZoneInfo("Asia/Tokyo"))
    ny = start.astimezone(ZoneInfo("America/New_York"))
    ny_end = end.astimezone(ZoneInfo("America/New_York"))
    return (
        f"<t:{start_unix}:F> - <t:{end_unix}:t>\n"
        f"• 🇯🇵 Tokyo: `{tokyo:%m/%d %H:%M} - {tokyo_end:%H:%M} {tokyo.tzname()}`\n"
        f"• 🇺🇸 US Eastern: `{ny:%m/%d %H:%M} - {ny_end:%H:%M} {ny.tzname()}`"
    )


def build_ai_confirmation_embed(plan: CalendarActionPlan) -> discord.Embed:
    """Build a clear confirmation embed showing the proposed calendar change."""
    action_titles = {
        "create": ("➕ Confirm New Calendar Event", discord.Color.green()),
        "update": ("✏️ Confirm Calendar Event Update", discord.Color.gold()),
        "delete": ("🗑️ Confirm Calendar Event Deletion", discord.Color.red()),
    }
    title, color = action_titles.get(plan.action, ("Calendar Change", discord.Color.blurple()))
    embed = discord.Embed(
        title=title,
        description=plan.summary_reason,
        color=color,
    )

    if plan.action == "delete" and plan.target_event is not None:
        ev = plan.target_event
        embed.add_field(name="Event to Delete", value=ev.title, inline=False)
        embed.add_field(
            name="Scheduled Time",
            value=_format_event_window(ev.start, ev.end),
            inline=False,
        )
        if ev.recurring_event_id:
            scope_text = "Entire recurring series" if plan.scope == "series" else "This occurrence only"
            embed.add_field(name="Scope", value=scope_text, inline=True)
    elif plan.action == "create":
        assert plan.title is not None and plan.start is not None and plan.end is not None
        embed.add_field(name="Title", value=plan.title, inline=False)
        embed.add_field(name="Time", value=_format_event_window(plan.start, plan.end), inline=False)
        if plan.event_timezone:
            embed.add_field(name="Calendar Timezone", value=f"`{plan.event_timezone}`", inline=True)
        if plan.recurrence_rrule:
            embed.add_field(name="Recurrence", value=f"`{plan.recurrence_rrule}`", inline=True)
        if plan.location:
            embed.add_field(name="Location", value=plan.location, inline=True)
        if plan.description:
            embed.add_field(name="Notes", value=plan.description, inline=True)
    elif plan.action == "update" and plan.target_event is not None:
        ev = plan.target_event
        embed.add_field(name="Target Event", value=ev.title, inline=False)
        embed.add_field(
            name="Current Time",
            value=_format_event_window(ev.start, ev.end),
            inline=False,
        )
        new_title = plan.title or ev.title
        new_start = plan.start or ev.start
        new_end = plan.end or ev.end
        if new_title != ev.title:
            embed.add_field(name="New Title", value=new_title, inline=False)
        if new_start != ev.start or new_end != ev.end:
            embed.add_field(
                name="New Time",
                value=_format_event_window(new_start, new_end),
                inline=False,
            )
        if plan.event_timezone:
            embed.add_field(name="Calendar Timezone", value=f"`{plan.event_timezone}`", inline=True)
        if plan.recurrence_rrule:
            embed.add_field(name="Recurrence", value=f"`{plan.recurrence_rrule}`", inline=True)
        if ev.recurring_event_id:
            scope_text = "Entire recurring series" if plan.scope == "series" else "This occurrence only"
            embed.add_field(name="Scope", value=scope_text, inline=True)
        if plan.location is not None:
            embed.add_field(name="New Location", value=plan.location, inline=True)
        if plan.description is not None:
            embed.add_field(name="New Notes", value=plan.description, inline=True)

    embed.set_footer(text="Click Confirm within 2 minutes to apply this change to Google Calendar.")
    return embed


class CalendarConfirmView(discord.ui.View):
    """Interactive Confirm / Cancel buttons for applying a Gemini calendar edit."""

    def __init__(
        self,
        requester_id: int,
        plan: CalendarActionPlan,
        calendar_client: CalendarBackend,
        on_committed: Callable[[], Awaitable[str | None]] | None = None,
        on_error: Callable[[str, BaseException], Awaitable[None]] | None = None,
        timeout: float = 120.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.plan = plan
        self.calendar_client = calendar_client
        self._on_committed = on_committed
        self._on_error = on_error
        self.message: discord.Message | None = None

        confirm_style = (
            discord.ButtonStyle.danger
            if plan.action == "delete"
            else discord.ButtonStyle.success
        )
        self.confirm_button = discord.ui.Button(label="Confirm", style=confirm_style, emoji="✅")
        self.cancel_button = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌")
        self.confirm_button.callback = self._on_confirm
        self.cancel_button.callback = self._on_cancel
        self.add_item(self.confirm_button)
        self.add_item(self.cancel_button)

    def _disable_all(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Only the user who ran `/ai` can confirm or cancel this change.",
                ephemeral=True,
            )
            return False
        return True

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        self._disable_all()
        await interaction.response.edit_message(content="⏳ Applying change to Google Calendar...", view=self)
        try:
            result_text = await self._execute_plan()
            if self._on_committed is not None:
                note = await self._on_committed()
                if note:
                    result_text = f"{result_text}\n{note}"
            else:
                await self.calendar_client.get_schedule(force_refresh=True)
        except Exception as exc:
            logger.exception("Failed to execute AI calendar action")
            if self._on_error is not None:
                await self._on_error("AI calendar confirmation (/ai)", exc)
            await interaction.edit_original_response(
                content=f"❌ Failed to update Google Calendar: `{exc}`",
                view=self,
            )
            self.stop()
            return

        done_embed = discord.Embed(
            title="✅ Calendar Updated",
            description=result_text,
            color=discord.Color.green(),
        )
        await interaction.edit_original_response(content=None, embed=done_embed, view=self)
        self.stop()

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self._disable_all()
        cancel_embed = discord.Embed(
            title="Cancelled",
            description="No changes were made to Google Calendar.",
            color=discord.Color.light_grey(),
        )
        await interaction.response.edit_message(content=None, embed=cancel_embed, view=self)
        self.stop()

    async def on_timeout(self) -> None:
        self._disable_all()
        if self.message is not None:
            try:
                await self.message.edit(
                    content="⌛ Confirmation timed out. No changes were made.",
                    view=self,
                )
            except discord.HTTPException:
                pass

    async def _execute_plan(self) -> str:
        plan = self.plan
        if plan.action == "delete":
            assert plan.target_event is not None
            target_id = (
                plan.target_event.recurring_event_id
                if plan.scope == "series" and plan.target_event.recurring_event_id
                else plan.target_event.event_id
            )
            await self.calendar_client.delete_event(target_id)
            return f"Deleted **{plan.target_event.title}** from Google Calendar."

        recurrence = [plan.recurrence_rrule] if plan.recurrence_rrule else None

        if plan.action == "create":
            assert plan.title is not None and plan.start is not None and plan.end is not None
            created = await self.calendar_client.create_event(
                title=plan.title,
                start=plan.start,
                end=plan.end,
                location=plan.location,
                description=plan.description,
                event_timezone=plan.event_timezone,
                recurrence=recurrence,
            )
            extra = f"\nRecurrence: `{plan.recurrence_rrule}`" if plan.recurrence_rrule else ""
            return f"Created **{created.title}**\n{_format_event_window(created.start, created.end)}{extra}"

        if plan.action == "update":
            assert plan.target_event is not None
            target_id = (
                plan.target_event.recurring_event_id
                if plan.scope == "series" and plan.target_event.recurring_event_id
                else plan.target_event.event_id
            )
            updated = await self.calendar_client.update_event(
                event_id=target_id,
                title=plan.title,
                start=plan.start,
                end=plan.end,
                location=plan.location,
                description=plan.description,
                event_timezone=plan.event_timezone,
                recurrence=recurrence,
                fallback_start=plan.target_event.start,
                fallback_end=plan.target_event.end,
            )
            extra = f"\nRecurrence: `{plan.recurrence_rrule}`" if plan.recurrence_rrule else ""
            return f"Updated **{updated.title}**\n{_format_event_window(updated.start, updated.end)}{extra}"

        raise RuntimeError(f"Unsupported action: {plan.action}")


class StudyScheduleBot(discord.Client):
    """Discord bot that syncs calendar events daily and supports AI-assisted edits."""

    def __init__(
        self,
        config: BotConfig,
        calendar_client: CalendarBackend,
        ai_planner: GeminiCalendarPlanner | None = None,
        version_info: VersionInfo | None = None,
        startup_log_buffer: StartupLogBuffer | None = None,
        error_cooldown_seconds: float = 300.0,
    ) -> None:
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.config = config
        self.calendar_client = calendar_client
        self.ai_planner = ai_planner
        self.version_info = version_info or get_version_info()
        self.startup_log_buffer = startup_log_buffer
        self._error_cooldown_seconds = error_cooldown_seconds
        self._startup_report_sent = False
        self._last_error_sent: dict[tuple[str, str, str], tuple[float, int]] = {}
        self.settings_store = GuildSettingsStore(config.guild_settings_file)
        self.snapshot_store = CalendarSnapshotStore(config.calendar_snapshot_file)
        self._next_run_by_guild: dict[int, datetime] = {}
        self._daily_sync_task: asyncio.Task[None] | None = None
        self._reminder_task: asyncio.Task[None] | None = None
        self._register_commands()

    def _get_reminder_zoneinfo(self, settings: GuildSettings) -> ZoneInfo:
        try:
            return ZoneInfo(settings.reminder_timezone)
        except ZoneInfoNotFoundError:
            return ZoneInfo(DEFAULT_REMINDER_TIMEZONE)

    def _refresh_guild_next_run(self, settings: GuildSettings) -> datetime | None:
        if not settings.has_reminder_schedule:
            self._next_run_by_guild.pop(settings.guild_id, None)
            return None

        assert settings.reminder_day is not None
        assert settings.reminder_hour is not None
        assert settings.reminder_minute is not None
        reminder_tz = self._get_reminder_zoneinfo(settings)
        nxt = next_weekly_run(
            now=datetime.now(reminder_tz),
            target_weekday=settings.reminder_day,
            hour=settings.reminder_hour,
            minute=settings.reminder_minute,
            tz=reminder_tz,
        )
        self._next_run_by_guild[settings.guild_id] = nxt
        return nxt

    def _register_commands(self) -> None:
        @self.tree.command(
            name="set_channel",
            description="Set the channel in this server where weekly reminders will be posted",
        )
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.describe(channel="Target text channel for reminders")
        async def set_channel_command(
            interaction: discord.Interaction,
            channel: discord.TextChannel,
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "Please run this command inside a Discord server.",
                    ephemeral=True,
                )
                return

            self.settings_store.set_channel(interaction.guild_id, channel.id)
            await interaction.response.send_message(
                f"✅ Reminder channel for this server set to {channel.mention}.",
                ephemeral=True,
            )

        @self.tree.command(
            name="set_reminder",
            description="Configure or disable the weekly study session reminder for this server",
        )
        @app_commands.default_permissions(manage_guild=True)
        @app_commands.choices(day=WEEKDAY_OR_OFF_CHOICES)
        @app_commands.describe(
            day="Day of the week to send the reminder, or Off to disable",
            time="24-hour time in HH:MM format (e.g., 10:00 or 20:30); required unless day is Off",
            timezone="Reminder schedule timezone (default: Asia/Tokyo)",
            dm_user="Optional user (or user ID) to DM instead of posting to a channel",
        )
        async def set_reminder_command(
            interaction: discord.Interaction,
            day: int,
            time: str | None = None,
            timezone: str | None = None,
            dm_user: discord.User | None = None,
        ) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "Please run this command inside a Discord server.",
                    ephemeral=True,
                )
                return

            if day == -1:
                settings = self.settings_store.clear_reminder(interaction.guild_id)
                self._refresh_guild_next_run(settings)
                await interaction.response.send_message(
                    "✅ Automatic weekly reminders disabled for this server.",
                    ephemeral=True,
                )
                return

            if not time:
                await interaction.response.send_message(
                    "❌ Please provide `time` in `HH:MM` format (e.g., `10:00` or `20:30`).",
                    ephemeral=True,
                )
                return

            try:
                hour, minute = parse_reminder_time(time)
            except ValueError as exc:
                await interaction.response.send_message(f"❌ Invalid time: `{exc}`", ephemeral=True)
                return

            tz_name = (timezone or DEFAULT_REMINDER_TIMEZONE).strip()
            try:
                ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                await interaction.response.send_message(
                    f"❌ Invalid timezone: `{tz_name}`.\n"
                    "Use a standard IANA timezone such as `Asia/Tokyo` or `America/New_York`.",
                    ephemeral=True,
                )
                return

            dm_user_id = dm_user.id if dm_user is not None else None
            settings = self.settings_store.set_reminder(
                guild_id=interaction.guild_id,
                day=day,
                hour=hour,
                minute=minute,
                timezone_name=tz_name,
                dm_user_id=dm_user_id,
            )
            nxt = self._refresh_guild_next_run(settings)
            assert nxt is not None
            next_unix = int(nxt.timestamp())

            if dm_user is not None:
                target_note = f"Delivery target: DM to {dm_user.mention} (`{dm_user.id}`)"
            elif settings.channel_id is not None:
                target_note = f"Delivery target: <#{settings.channel_id}>"
            else:
                target_note = "⚠️ No channel set yet — run `/set_channel` (or pass `dm_user` here)."

            await interaction.response.send_message(
                f"✅ Weekly reminder enabled: **{WEEKDAY_LABELS[day]} {hour:02d}:{minute:02d}** (`{tz_name}`).\n"
                f"Next run: <t:{next_unix}:F> (<t:{next_unix}:R>)\n"
                f"{target_note}",
                ephemeral=True,
            )

        @set_reminder_command.autocomplete("timezone")
        async def timezone_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            query = current.strip().lower()
            return [
                app_commands.Choice(name=tz, value=tz)
                for tz in COMMON_TIMEZONES
                if query in tz.lower()
            ]

        @self.tree.command(
            name="ai",
            description="Ask Gemini AI to create, update, or cancel a study session (with confirmation)",
        )
        @app_commands.default_permissions(manage_messages=True)
        @app_commands.describe(instruction="Natural-language request (e.g., Cancel this Saturday's session)")
        async def ai_command(interaction: discord.Interaction, instruction: str) -> None:
            if self.ai_planner is None:
                await interaction.response.send_message(
                    "❌ Gemini AI is not configured. Set `GEMINI_API_KEY` in `.env` and restart the bot.",
                    ephemeral=True,
                )
                return

            if not self.calendar_client.supports_write:
                await interaction.response.send_message(
                    "❌ Calendar write access is not configured. Set `GOOGLE_CALENDAR_ID` and "
                    "`GOOGLE_SERVICE_ACCOUNT_FILE` in `.env` (shared with \"Make changes to events\" permission).",
                    ephemeral=True,
                )
                return

            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                schedule = await self.calendar_client.get_schedule(force_refresh=True)
                tz = (
                    self._get_reminder_zoneinfo(self.settings_store.get(interaction.guild_id))
                    if interaction.guild_id is not None
                    else ZoneInfo(DEFAULT_REMINDER_TIMEZONE)
                )
                plan = await self.ai_planner.plan(
                    instruction=instruction,
                    events=schedule.events,
                    now=datetime.now(tz),
                    default_timezone=tz,
                )
            except Exception as exc:
                logger.exception("AI planning failed")
                await self.report_error(
                    "Command /ai (planning)",
                    exc,
                    extra=(
                        f"User: {interaction.user} ({interaction.user.id})\n"
                        f"Guild: {interaction.guild_id}\n"
                        f"Instruction: {instruction[:200]}"
                    ),
                )
                await interaction.followup.send(f"❌ AI request failed: `{exc}`", ephemeral=True)
                return

            if plan.action == "clarify":
                await interaction.followup.send(f"ℹ️ {plan.summary_reason}", ephemeral=True)
                return

            pre_events = schedule.events

            async def _after_ai_commit() -> str | None:
                updated_schedule = await self.calendar_client.get_schedule(force_refresh=True)
                self.snapshot_store.save(updated_schedule)
                affects_this_week = plan_affects_this_week(
                    plan=plan,
                    pre_events=pre_events,
                    this_week_start=updated_schedule.this_week_start,
                    this_week_end=updated_schedule.this_week_end,
                )
                if not affects_this_week:
                    return "ℹ️ Updated an event outside this week — no reminder sent."

                notice = f"🔔 **{interaction.user.display_name}** updated this week's schedule:"
                notified = await self.notify_schedule_updated(
                    announcement_prefix=f"🔔 **Updated by {interaction.user.display_name}**",
                    notice_text=notice,
                    priority_guild_id=interaction.guild_id,
                )
                if notified:
                    return f"📣 Sent updated reminder to: {', '.join(notified)}"
                return "ℹ️ No reminder channel or DM user configured yet — skipped re-sending reminder."

            embed = build_ai_confirmation_embed(plan)
            async def _on_confirm_error(context: str, exc: BaseException) -> None:
                await self.report_error(
                    context,
                    exc,
                    extra=(
                        f"User: {interaction.user} ({interaction.user.id})\n"
                        f"Guild: {interaction.guild_id}\n"
                        f"Action: {plan.action}"
                    ),
                )

            view = CalendarConfirmView(
                requester_id=interaction.user.id,
                plan=plan,
                calendar_client=self.calendar_client,
                on_committed=_after_ai_commit,
                on_error=_on_confirm_error,
            )
            sent_msg = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
            view.message = sent_msg

        @self.tree.command(
            name="sync_calendar",
            description="Force an immediate refresh of this week and next week from the calendar",
        )
        @app_commands.default_permissions(manage_messages=True)
        async def sync_calendar_command(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                schedule, changed, _notified = await self.sync_calendar(notify_on_change=False)
            except Exception as exc:
                logger.exception("Manual calendar sync failed")
                await self.report_error(
                    "Command /sync_calendar",
                    exc,
                    extra=f"User: {interaction.user} ({interaction.user.id})\nGuild: {interaction.guild_id}",
                )
                await interaction.followup.send(f"❌ Calendar sync failed: `{exc}`", ephemeral=True)
                return

            this_count = len(schedule.events_in_range(schedule.this_week_start, schedule.this_week_end))
            next_count = len(schedule.events_in_range(schedule.next_week_start, schedule.next_week_end))
            change_note = (
                "\nℹ️ Calendar changes detected since last sync (no reminder sent)."
                if changed
                else ""
            )
            await interaction.followup.send(
                f"✅ Calendar synced! Found **{this_count}** event(s) this week and **{next_count}** event(s) next week.{change_note}",
                ephemeral=True,
            )

        @self.tree.command(
            name="remind_now",
            description="Immediately send this week's reminder to the configured channel or DM user",
        )
        @app_commands.default_permissions(manage_messages=True)
        async def remind_now_command(interaction: discord.Interaction) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "Please run this command inside a Discord server.",
                    ephemeral=True,
                )
                return

            await interaction.response.defer(ephemeral=True, thinking=True)
            settings = self.settings_store.get(interaction.guild_id)
            try:
                target_label = await self.post_weekly_reminder(settings)
            except Exception as exc:
                logger.exception("Manual reminder failed for guild %s", interaction.guild_id)
                await self.report_error(
                    "Command /remind_now",
                    exc,
                    extra=f"User: {interaction.user} ({interaction.user.id})\nGuild: {interaction.guild_id}",
                )
                await interaction.followup.send(f"❌ Failed to send reminder: `{exc}`", ephemeral=True)
                return

            await interaction.followup.send(
                f"✅ Sent this week's study session reminder to {target_label}.",
                ephemeral=True,
            )

        @self.tree.command(
            name="bot_status",
            description="Check this server's bot configuration, AI readiness, and calendar sync status",
        )
        async def bot_status_command(interaction: discord.Interaction) -> None:
            if interaction.guild_id is None:
                await interaction.response.send_message(
                    "Please run this command inside a Discord server.",
                    ephemeral=True,
                )
                return

            await interaction.response.defer(ephemeral=True, thinking=True)
            embed = await self.build_status_embed(guild_id=interaction.guild_id)
            await interaction.followup.send(embed=embed, ephemeral=True)

        async def _on_app_command_error(
            interaction: discord.Interaction,
            error: app_commands.AppCommandError,
        ) -> None:
            cmd_name = interaction.command.name if interaction.command else "unknown"
            orig = getattr(error, "original", error)
            logger.error("Unhandled app command error in /%s", cmd_name, exc_info=orig)
            await self.report_error(
                f"App command /{cmd_name}",
                orig,
                extra=(
                    f"User: {interaction.user} ({interaction.user.id})\n"
                    f"Guild: {interaction.guild_id}"
                ),
            )
            if not interaction.response.is_done():
                try:
                    await interaction.response.send_message(
                        f"❌ Command failed: `{orig}`",
                        ephemeral=True,
                    )
                except discord.HTTPException:
                    pass

        self.tree.on_error = _on_app_command_error

    async def build_status_embed(self, guild_id: int | None = None) -> discord.Embed:
        """Build the /bot_status embed for a specific guild or an overall startup summary."""
        local_tz = get_local_timezone()
        now = datetime.now(local_tz)

        try:
            schedule = await self.calendar_client.get_schedule()
            this_count = len(schedule.events_in_range(schedule.this_week_start, schedule.this_week_end))
            next_count = len(schedule.events_in_range(schedule.next_week_start, schedule.next_week_end))
            sync_unix = int(schedule.synced_at.timestamp())
            mode = "Read/Write (Service Account)" if self.calendar_client.supports_write else "Read-Only (iCal)"
            cal_status = (
                f"✅ Connected — {mode} (last synced <t:{sync_unix}:R>)\n"
                f"This week: **{this_count}** | Next week: **{next_count}**"
            )
        except Exception as exc:
            cal_status = f"❌ Error: `{exc}`"

        ai_status = (
            f"✅ Enabled (`{self.config.gemini_model}`)"
            if self.ai_planner is not None
            else "Disabled (set `GEMINI_API_KEY` in `.env`)"
        )

        embed = discord.Embed(
            title="🤖 Schedule Bot Status",
            color=discord.Color.green() if cal_status.startswith("✅") else discord.Color.orange(),
            timestamp=now,
        )

        if guild_id is not None:
            settings = self.settings_store.get(guild_id)
            next_run = self._next_run_by_guild.get(guild_id)
            if next_run is None and settings.has_reminder_schedule:
                next_run = self._refresh_guild_next_run(settings)

            if next_run is not None:
                next_unix = int(next_run.timestamp())
                reminder_text = f"{settings.reminder_summary}\nNext: <t:{next_unix}:F> (<t:{next_unix}:R>)"
            else:
                reminder_text = settings.reminder_summary

            if settings.dm_user_id is not None:
                target_text = f"DM <@{settings.dm_user_id}>"
            elif settings.channel_id is not None:
                target_text = f"<#{settings.channel_id}>"
            else:
                target_text = "Not set (use `/set_channel` or `dm_user` in `/set_reminder`)"

            embed.add_field(name="Delivery Target", value=target_text, inline=True)
            embed.add_field(
                name="Display Timezones",
                value=", ".join(DEFAULT_DISPLAY_TIMEZONES),
                inline=True,
            )
            embed.add_field(
                name="Bot Version",
                value=self.version_info.format_for_discord(),
                inline=True,
            )
            embed.add_field(name="Gemini AI (/ai)", value=ai_status, inline=False)
            embed.add_field(name="Weekly Reminder", value=reminder_text, inline=False)
            embed.add_field(name="Calendar Sync (This & Next Week)", value=cal_status, inline=False)
            return embed

        all_settings = self.settings_store.list_all()
        if all_settings:
            summary_lines: list[str] = []
            for settings in all_settings:
                if settings.dm_user_id is not None:
                    target = f"DM <@{settings.dm_user_id}>"
                elif settings.channel_id is not None:
                    target = f"<#{settings.channel_id}>"
                else:
                    target = "No target"
                next_run = self._next_run_by_guild.get(settings.guild_id)
                if next_run is None and settings.has_reminder_schedule:
                    next_run = self._refresh_guild_next_run(settings)
                next_part = f" (next <t:{int(next_run.timestamp())}:R>)" if next_run is not None else ""
                summary_lines.append(
                    f"• Guild `{settings.guild_id}`: {target} — {settings.reminder_summary}{next_part}"
                )
            reminders_summary = "\n".join(summary_lines)[:1024]
        else:
            reminders_summary = "No servers configured yet."

        debug_target = (
            f"DM <@{self.config.discord_debug_user_id}>"
            if self.config.discord_debug_user_id is not None
            else "Disabled"
        )
        embed.add_field(name="Connected Servers", value=str(len(self.guilds)), inline=True)
        embed.add_field(
            name="Display Timezones",
            value=", ".join(DEFAULT_DISPLAY_TIMEZONES),
            inline=True,
        )
        embed.add_field(
            name="Bot Version",
            value=self.version_info.format_for_discord(),
            inline=True,
        )
        embed.add_field(name="Debug Notifications", value=debug_target, inline=True)
        embed.add_field(name="Gemini AI (/ai)", value=ai_status, inline=False)
        embed.add_field(name="Configured Reminders", value=reminders_summary, inline=False)
        embed.add_field(name="Calendar Sync (This & Next Week)", value=cal_status, inline=False)
        return embed

    async def setup_hook(self) -> None:
        if self.config.discord_guild_id is not None:
            guild = discord.Object(id=self.config.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info("Synced slash commands to guild %s", self.config.discord_guild_id)
        else:
            await self.tree.sync()
            logger.info("Synced global slash commands")

        for settings in self.settings_store.list_all():
            self._refresh_guild_next_run(settings)

        self._daily_sync_task = asyncio.create_task(self.daily_sync_loop())
        self._reminder_task = asyncio.create_task(self.weekly_reminder_loop())

    async def close(self) -> None:
        for task in (self._daily_sync_task, self._reminder_task):
            if task is not None and not task.done():
                task.cancel()
        await super().close()

    async def _send_debug_dm(
        self,
        *,
        embed: discord.Embed,
        file: discord.File | None = None,
    ) -> bool:
        user_id = self.config.discord_debug_user_id
        if user_id is None:
            return False
        try:
            user = await self._resolve_dm_user(user_id)
            if file is not None:
                await user.send(
                    embed=embed,
                    file=file,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await user.send(
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return True
        except Exception as delivery_exc:
            logger.warning("Failed to send debug DM to user %s: %s", user_id, delivery_exc)
            return False

    async def report_error(
        self,
        context: str,
        exc: BaseException,
        extra: str | None = None,
    ) -> bool:
        """Send detailed error content to the configured debug Discord account."""
        if self.config.discord_debug_user_id is None:
            return False

        sig = (context, type(exc).__name__, str(exc))
        now_mono = time.monotonic()
        suppressed_count = 0
        prev = self._last_error_sent.get(sig)
        if prev is not None and self._error_cooldown_seconds > 0:
            last_time, prev_suppressed = prev
            if now_mono - last_time < self._error_cooldown_seconds:
                self._last_error_sent[sig] = (last_time, prev_suppressed + 1)
                return False
            suppressed_count = prev_suppressed

        embed, full_tb = build_error_embed(
            context=context,
            exc=exc,
            timestamp=datetime.now(get_local_timezone()),
            extra=extra,
            suppressed_count=suppressed_count,
        )
        attachment = (
            discord.File(io.BytesIO(full_tb.encode("utf-8")), filename="error_traceback.txt")
            if full_tb is not None
            else None
        )
        sent = await self._send_debug_dm(embed=embed, file=attachment)
        if sent:
            self._last_error_sent[sig] = (now_mono, 0)
        return sent

    async def send_startup_debug_report(self) -> bool:
        """Send captured startup logs and bot status to the configured debug Discord account."""
        if self.config.discord_debug_user_id is None:
            return False

        log_text = ""
        if self.startup_log_buffer is not None:
            log_text = self.startup_log_buffer.get_text()
            logging.getLogger().removeHandler(self.startup_log_buffer)
            self.startup_log_buffer.clear()

        now = datetime.now(get_local_timezone())
        log_embed = build_startup_log_embed(
            log_text=log_text,
            timestamp=now,
            version_label=self.version_info.short_label,
        )
        status_embed = await self.build_status_embed(guild_id=None)

        sent_log = await self._send_debug_dm(embed=log_embed)
        sent_status = await self._send_debug_dm(embed=status_embed)
        return sent_log and sent_status

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (id=%s)", self.user, self.user.id if self.user else "?")
        if self.config.discord_debug_user_id is not None and not self._startup_report_sent:
            self._startup_report_sent = True
            try:
                await self.send_startup_debug_report()
            except Exception as exc:
                logger.warning("Failed to send startup debug report: %s", exc)

    async def on_error(self, event_method: str, *args: object, **kwargs: object) -> None:
        _exc_type, exc, _tb = sys.exc_info()
        logger.exception("Unhandled Discord event error in %s", event_method)
        if exc is not None:
            await self.report_error(f"Discord event: {event_method}", exc)

    async def _resolve_target_channel(self, channel_id: int) -> discord.abc.Messageable:
        channel = self.get_channel(channel_id)
        if channel is None:
            channel = await self.fetch_channel(channel_id)
        if not isinstance(channel, discord.abc.Messageable):
            raise RuntimeError(f"Channel {channel_id} does not support text messages")
        return channel

    async def _resolve_dm_user(self, user_id: int) -> discord.User:
        user = self.get_user(user_id)
        if user is None:
            user = await self.fetch_user(user_id)
        return user

    async def post_weekly_reminder(
        self,
        settings: GuildSettings,
        announcement_prefix: str | None = None,
        notice_text: str | None = None,
    ) -> str:
        """Refresh the calendar and send this week's schedule to the configured DM user or channel."""
        if settings.dm_user_id is None and settings.channel_id is None:
            raise RuntimeError("No target channel or DM user configured. Run /set_channel or /set_reminder.")

        schedule = await self.calendar_client.get_schedule(force_refresh=True)
        events = schedule.events_in_range(schedule.this_week_start, schedule.this_week_end)

        embed = build_schedule_embed(
            events=events,
            window_start=schedule.this_week_start,
            window_end=schedule.this_week_end,
            local_tz=ZoneInfo(DEFAULT_WEEK_TIMEZONE),
            display_timezones=DISPLAY_TIMEZONES,
            scope_label="This Week",
            is_scheduled=True,
            announcement_prefix=announcement_prefix,
            calendar_web_url=self.config.calendar_web_url or self.calendar_client.calendar_web_url,
        )

        if settings.dm_user_id is not None:
            user = await self._resolve_dm_user(settings.dm_user_id)
            try:
                await user.send(
                    content=notice_text,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.Forbidden as exc:
                raise RuntimeError(
                    f"Cannot send DM to user {settings.dm_user_id} (DMs may be disabled)"
                ) from exc
            logger.info(
                "Sent weekly reminder DM to user=%s for guild=%s (%d events)",
                settings.dm_user_id,
                settings.guild_id,
                len(events),
            )
            return f"DM <@{settings.dm_user_id}>"

        assert settings.channel_id is not None
        channel = await self._resolve_target_channel(settings.channel_id)
        await channel.send(
            content=notice_text,
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        logger.info(
            "Posted weekly reminder to guild=%s channel=%s (%d events)",
            settings.guild_id,
            settings.channel_id,
            len(events),
        )
        return f"<#{settings.channel_id}>"

    async def notify_schedule_updated(
        self,
        announcement_prefix: str,
        notice_text: str | None = None,
        priority_guild_id: int | None = None,
    ) -> list[str]:
        """Send an updated reminder to configured reminder targets after a schedule change."""
        notified: list[str] = []
        seen_guilds: set[int] = set()

        candidates: list[GuildSettings] = []
        if priority_guild_id is not None:
            guild_settings = self.settings_store.get(priority_guild_id)
            if guild_settings.dm_user_id is not None or guild_settings.channel_id is not None:
                candidates.append(guild_settings)
                seen_guilds.add(priority_guild_id)

        for settings in self.settings_store.list_all():
            if settings.guild_id in seen_guilds:
                continue
            if not settings.has_reminder_schedule:
                continue
            if settings.dm_user_id is None and settings.channel_id is None:
                continue
            candidates.append(settings)
            seen_guilds.add(settings.guild_id)

        for settings in candidates:
            try:
                target = await self.post_weekly_reminder(
                    settings,
                    announcement_prefix=announcement_prefix,
                    notice_text=notice_text,
                )
                notified.append(target)
            except Exception as exc:
                logger.exception(
                    "Failed to send schedule-updated reminder for guild %s",
                    settings.guild_id,
                )
                await self.report_error(
                    "Schedule-updated reminder",
                    exc,
                    extra=f"Guild: {settings.guild_id}",
                )

        return notified

    async def sync_calendar(
        self,
        notify_on_change: bool = False,
    ) -> tuple[CachedSchedule, bool, list[str]]:
        """Refresh this week + next week cache; only notify if notify_on_change is explicitly True."""
        previous = self.snapshot_store.load()
        schedule = await self.calendar_client.get_schedule(force_refresh=True)
        changed = previous is not None and has_overlapping_changes(previous, schedule)
        self.snapshot_store.save(schedule)

        notified: list[str] = []
        if notify_on_change and changed:
            logger.info("Calendar changes detected during sync; sending updated reminders.")
            notified = await self.notify_schedule_updated(
                announcement_prefix="🔔 **Schedule Updated (Daily Sync)**",
            )

        logger.info(
            "Calendar sync completed for %s (%d events across 2 weeks, changed=%s)",
            schedule.source,
            len(schedule.events),
            changed,
        )
        return schedule, changed, notified

    async def daily_sync_loop(self) -> None:
        """Background loop that silently syncs this week and next week once per day."""
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self.sync_calendar(notify_on_change=False)
                await asyncio.sleep(timedelta(hours=24).total_seconds())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error in daily_sync_loop; retrying in 1 hour")
                await self.report_error("daily_sync_loop", exc)
                await asyncio.sleep(3600.0)

    async def weekly_reminder_loop(self) -> None:
        """Background loop checking per-guild weekly reminder schedules."""
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                for settings in self.settings_store.list_all():
                    if not settings.has_reminder_schedule:
                        continue
                    if settings.dm_user_id is None and settings.channel_id is None:
                        continue

                    reminder_tz = self._get_reminder_zoneinfo(settings)
                    now = datetime.now(reminder_tz)
                    target_run = self._next_run_by_guild.get(settings.guild_id)
                    if target_run is None:
                        target_run = self._refresh_guild_next_run(settings)
                    if target_run is None or now < target_run:
                        continue

                    slot_key = target_run.isoformat()
                    if settings.last_sent_slot == slot_key:
                        logger.info(
                            "Slot %s already sent for guild %s; skipping duplicate.",
                            slot_key,
                            settings.guild_id,
                        )
                    else:
                        try:
                            await self.post_weekly_reminder(settings)
                            self.settings_store.mark_sent(settings.guild_id, slot_key)
                        except Exception as exc:
                            logger.exception(
                                "Failed scheduled reminder for guild %s; will retry next tick",
                                settings.guild_id,
                            )
                            await self.report_error(
                                "Scheduled weekly reminder",
                                exc,
                                extra=f"Guild: {settings.guild_id}\nSlot: {slot_key}",
                            )
                            continue

                    self._refresh_guild_next_run(settings)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error in weekly_reminder_loop; retrying in 60s")
                await self.report_error("weekly_reminder_loop", exc)
                await asyncio.sleep(60.0)
