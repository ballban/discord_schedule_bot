"""Entrypoint for the Discord Google Calendar reminder and AI assistant bot."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from src.ai_planner import GeminiCalendarPlanner
from src.bot import StudyScheduleBot
from src.calendar_client import (
    CalendarBackend,
    GoogleCalendarServiceClient,
    PublicICalClient,
)
from src.config import ConfigError, load_config
from src.debug_notifier import DEFAULT_LOG_FORMAT, StartupLogBuffer
from src.version import get_version_info


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format=DEFAULT_LOG_FORMAT,
    )

    project_root = Path(__file__).resolve().parent
    try:
        config = load_config(base_dir=project_root)
    except ConfigError as exc:
        print(f"\n[Configuration error]\n{exc}\n", file=sys.stderr)
        print("See README.md and .env.example for setup instructions.", file=sys.stderr)
        return 1

    startup_log_buffer: StartupLogBuffer | None = None
    if config.discord_debug_user_id is not None:
        startup_log_buffer = StartupLogBuffer(max_lines=60)
        logging.getLogger().addHandler(startup_log_buffer)

    calendar_client: CalendarBackend
    if config.has_service_account:
        assert config.google_calendar_id is not None
        assert config.google_service_account_file is not None
        calendar_client = GoogleCalendarServiceClient(
            calendar_id=config.google_calendar_id,
            service_account_file=config.google_service_account_file,
        )
    else:
        assert config.ical_url is not None
        calendar_client = PublicICalClient(ical_url=config.ical_url)

    ai_planner = (
        GeminiCalendarPlanner(api_key=config.gemini_api_key, model=config.gemini_model)
        if config.gemini_api_key
        else None
    )

    version_info = get_version_info(base_dir=project_root)
    logging.getLogger(__name__).info("Starting discord_schedule_bot %s", version_info.short_label)

    bot = StudyScheduleBot(
        config=config,
        calendar_client=calendar_client,
        ai_planner=ai_planner,
        version_info=version_info,
        startup_log_buffer=startup_log_buffer,
    )
    try:
        bot.run(config.discord_token, log_handler=None)
    finally:
        if startup_log_buffer is not None:
            logging.getLogger().removeHandler(startup_log_buffer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
