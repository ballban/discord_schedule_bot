# Discord Study Session Reminder Bot (Google Calendar + Gemini AI)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

A Discord bot that syncs with a dedicated **Google Calendar** (via an isolated Service Account for read/write, or a read-only public iCal URL), sends scheduled weekly reminders per server/DM, and lets admins create, update, or cancel sessions in natural language via **Gemini AI** with interactive confirmation buttons.

## Features

- **Isolated Calendar Access (Service Account)**: Share only your dedicated study-session calendar with the Google Service Account—your other personal or work calendars remain completely inaccessible.
- **Gemini AI Assistant with Confirmation (`/ai`)**: Ask in natural language (e.g., `"Cancel this Saturday's study session"` or `"Move Sunday's session 1 hour later"`). The bot shows an ephemeral **Confirm / Cancel** card before applying any change to Google Calendar; if the change affects this week, it immediately posts an updated reminder noting who updated it.
- **Per-Server Weekly Reminders**: Configure target channel (or DM recipient), reminder weekday/time, and schedule timezone (`Asia/Tokyo` default) per Discord server via `/set_reminder`.
- **Daily Two-Week Sync (Silent Cache Refresh)**: Refreshes this week and next week once per day in the background (and on demand via `/sync_calendar`) without sending extra notifications. Reminders are only posted at the scheduled weekly time, via `/remind_now`, or after an `/ai` edit affecting this week.
- **Cross-Timezone & DST Support**: Displays Discord dynamic timestamps (`<t:unix:F>`) alongside `Asia/Tokyo` and `America/New_York` times with automatic DST abbreviations.

---

## Configuration (`.env`)

Copy `.env.example` to `.env`:

- `DISCORD_TOKEN` *(required)*: Discord Bot Token (`Developer Portal -> Bot -> Reset Token`).
- `DISCORD_GUILD_ID` *(optional)*: Server ID for instant slash command sync.
- `DISCORD_DEBUG_USER_ID` *(optional)*: Discord user ID that receives startup logs and `bot_status` on every startup, plus detailed error tracebacks via DM whenever an error occurs.
- `GOOGLE_CALENDAR_ID` *(recommended)*: Your dedicated study-session Google Calendar ID (enables read/write for `/ai`).
- `GOOGLE_SERVICE_ACCOUNT_FILE` *(default: `credentials/google-service-account.json`)*: Path to your downloaded Service Account JSON key.
- `ICAL_URL` *(optional read-only fallback)*: Public Google Calendar share link or `.ics` URL (used only if `GOOGLE_CALENDAR_ID` is blank; does not support `/ai` edits).
- `GEMINI_API_KEY` *(required for `/ai`)*: Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).
- `GEMINI_MODEL` *(default: `gemini-2.5-flash`)*: Gemini model name.

---

## 1. Google Service Account Setup (Isolated Single-Calendar Access)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Go to **APIs & Services -> Library**, search for **Google Calendar API**, and click **Enable**.
3. Go to **APIs & Services -> Credentials** -> **Create Credentials -> Service Account** and create an account (e.g., `discord-study-bot`).
4. Open the created Service Account:
   - Copy its email address (looks like `discord-study-bot@your-project.iam.gserviceaccount.com`).
   - Open the **Keys** tab -> **Add Key -> Create new key -> JSON**.
   - Move the downloaded JSON file to `credentials/google-service-account.json`.
5. Open [Google Calendar](https://calendar.google.com/) and locate **only** your dedicated study-session calendar:
   - Click `⋮` -> **Settings and sharing**.
   - Under **Share with specific people or groups**, add the Service Account email and set permission to **Make changes to events**.
   - Scroll to **Integrate calendar**, copy **Calendar ID**, and set `GOOGLE_CALENDAR_ID` in `.env`.

> Only the calendar you explicitly share with the Service Account can be read or modified by the bot.

---

## 2. Installation & Running

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure .env and credentials/google-service-account.json
Copy-Item .env.example .env

# 4. Run the bot
python main.py
```

---

## 3. Slash Commands

- `/set_channel <channel>` (`Manage Server`) — Set the target text channel for weekly reminders.
- `/set_reminder <day> [time] [timezone] [dm_user]` (`Manage Server`) — Enable, update, or disable (`Off`) weekly reminders; optionally set timezone (default `Asia/Tokyo`) or a DM recipient (`dm_user`).
- `/ai <instruction>` (`Manage Messages`) — Ask Gemini AI to create, update, or delete an event, with ephemeral **Confirm / Cancel** buttons and automatic reminder re-send if this week's schedule is affected.
- `/remind_now` (`Manage Messages`) — Immediately post this week's reminder to the configured channel or DM user.
- `/sync_calendar` (`Manage Messages`) — Force an immediate calendar refresh.
- `/bot_status` — Check delivery target, reminder schedule, Gemini AI status, and calendar sync status.

---

## 4. Running Tests

```powershell
pytest
```

---

## License

This project is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) (`LicenseRef-MITNC-1.0`).
