# AGENTS.md

Project guidelines and architecture rules for `discord_schedule_bot`.

## Language & Style

- Write **all** project files, code, comments, docstrings, tests, Discord embeds, slash command descriptions, and documentation in **English**.
- Keep modules small, typed (`from __future__ import annotations`), and decoupled from live network/Discord calls so unit tests run offline with injected fakes.

## Project Structure

- `main.py` — Application entrypoint; loads `.env` config, selects `GoogleCalendarServiceClient` (read/write) or `PublicICalClient` (read-only fallback), initializes `GeminiCalendarPlanner` if `GEMINI_API_KEY` is set, and starts `StudyScheduleBot`.
- `src/config.py` — Environment variable loading and validation (`BotConfig`, `load_config`, `parse_reminder_time`).
- `src/guild_settings.py` — Per-server persistent settings (`GuildSettingsStore`, saved to `data/guild_settings.json`) for reminder channel, weekly schedule, `reminder_timezone` (default `Asia/Tokyo`), and optional `dm_user_id`.
- `src/calendar_client.py` — `GoogleCalendarServiceClient` (Service Account read/write), `PublicICalClient` (read-only iCal fallback), `CalendarSnapshotStore`, and `has_overlapping_changes` for daily two-week sync.
- `src/ai_planner.py` — `GeminiCalendarPlanner` and `parse_action_plan` for natural-language `/ai` edits with `input_timezone` wall-clock parsing and `RRULE` validation.
- `src/formatter.py` — Discord Embed formatting (`build_schedule_embed`) with `<t:unix:F>` timestamps, `Asia/Tokyo` & `America/New_York` references, and clickable `Google Calendar` web links.
- `src/debug_notifier.py` — Startup log buffering (`StartupLogBuffer`) and Discord embed builders for startup logs and detailed error reports sent to `DISCORD_DEBUG_USER_ID`.
- `src/scheduler.py` — Next-run weekly schedule calculation (`next_weekly_run`).
- `src/bot.py` — `StudyScheduleBot`, slash commands (`/set_channel`, `/set_reminder`, `/ai`, `/remind_now`, `/sync_calendar`, `/bot_status`), `CalendarConfirmView`, and background `daily_sync_loop` / `weekly_reminder_loop`.
- `tests/` — Pytest suite covering config, guild settings, calendar clients/snapshots, AI planner, embed formatter, scheduler, and bot helpers.

## Domain & Scheduling Invariants

1. **Fixed Event Registration Timezone (`America/New_York`)**:
   - All events created or time/recurrence-updated via `/ai` must be stored in `America/New_York` (`DEFAULT_EVENT_TIMEZONE`) so US Daylight Saving Time transitions apply automatically.
2. **Weekly `RRULE` `BYDAY` Alignment**:
   - Single-day weekly `RRULE` values must match the weekday of `start` after converting to `America/New_York` (`_align_weekly_rrule`), not the user's input timezone weekday (e.g., Sunday 13:00 JST is Saturday 23:00 EST -> `BYDAY=SA`).
3. **LLM Timezone Handling**:
   - Never ask Gemini to perform cross-timezone math or emit `Z`/UTC offsets. Have Gemini emit wall-clock `start`/`end` plus `input_timezone`, and perform all conversions in Python via `zoneinfo.ZoneInfo`.
   - `recurrence_rrule` must default to `null` unless the user explicitly requests a repeating schedule.
4. **Reminder & Visibility Rules**:
   - `/ai` interactions are ephemeral (`ephemeral=True`). After confirmation, re-send an updated reminder (prefixed with the updater's display name) **only** if `plan_affects_this_week(...)` is `True`.
   - Weekly reminders are disabled per server until configured via `/set_reminder`.
   - Daily sync (`daily_sync_loop`) and `/sync_calendar` refresh the cache and snapshot silently (`notify_on_change=False`) without posting reminders; reminders are only sent on the configured weekly schedule, via `/remind_now`, or after confirming an `/ai` edit that affects this week.
   - Weekly windows run Monday `00:00:00` through next Monday `00:00:00` in `Asia/Tokyo` (`DEFAULT_WEEK_TIMEZONE`), and events are included strictly by their `start` time (`start <= ev.start < end`) so overnight Sunday events do not carry into the next week.
   - Daily change detection must compare only the overlapping window between snapshots (`has_overlapping_changes`) so Monday rollovers do not trigger false alerts.
   - Display timezones in reminder embeds are `Asia/Tokyo` and `America/New_York` (`DEFAULT_DISPLAY_TIMEZONES`).
   - If `DISCORD_DEBUG_USER_ID` is configured, send captured startup logs and global `bot_status` once per process startup in `on_ready`, and DM detailed error tracebacks (with cooldown deduping for identical errors and safe failure swallowing) on errors without exposing the debug user ID in guild `/bot_status` responses.

## Verification, Versioning & Security

- Bump `VERSION` (SemVer: patch for fixes/small tweaks, minor for new features/behavior changes, major for breaking changes) before committing and pushing code changes so `/bot_status` and container builds reflect the new release.
- Run tests after any code change:
  ```powershell
  .\.venv\Scripts\python.exe -m pytest -v
  ```
- Run the bot locally:
  ```powershell
  .\.venv\Scripts\python.exe main.py
  ```
- Never commit `.env`, `credentials/*.json`, `data/`, or `.venv/` (all ignored via `.gitignore`).
