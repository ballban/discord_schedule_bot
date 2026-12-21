"""Environment configuration loading and validation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from src.calendar_client import normalize_calendar_url

WEEKDAY_LABELS: dict[int, str] = {
    0: "Monday",
    1: "Tuesday",
    2: "Wednesday",
    3: "Thursday",
    4: "Friday",
    5: "Saturday",
    6: "Sunday",
}


class ConfigError(ValueError):
    """Raised when required environment configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class BotConfig:
    """Validated startup configuration loaded from .env."""

    discord_token: str
    discord_guild_id: int | None
    google_calendar_id: str | None
    google_service_account_file: Path | None
    ical_url: str | None
    calendar_web_url: str | None
    gemini_api_key: str | None
    gemini_model: str
    guild_settings_file: Path
    calendar_snapshot_file: Path
    discord_debug_user_id: int | None = None

    @property
    def has_service_account(self) -> bool:
        return bool(self.google_calendar_id and self.google_service_account_file)


def _parse_optional_int(raw: str | None, field_name: str) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"{field_name} must be a numeric ID, got: {raw!r}") from exc


def parse_reminder_time(raw: str) -> tuple[int, int]:
    """Parse 24-hour HH:MM time string into (hour, minute)."""
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Time must use HH:MM format, got: {raw!r}")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise ValueError(f"Time must be numeric HH:MM, got: {raw!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time is out of range (00:00-23:59): {raw!r}")
    return hour, minute


def load_config(
    env_path: Path | None = None,
    base_dir: Path | None = None,
    check_files: bool = True,
) -> BotConfig:
    """Load and validate startup configuration from .env and process environment."""
    root = (base_dir or Path.cwd()).resolve()
    resolved_env = env_path if env_path is not None else root / ".env"

    values: dict[str, str] = {}
    if resolved_env.exists():
        for k, v in dotenv_values(resolved_env).items():
            if v is not None:
                values[k] = v

    for key in (
        "DISCORD_TOKEN",
        "DISCORD_GUILD_ID",
        "DISCORD_DEBUG_USER_ID",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "ICAL_URL",
        "CALENDAR_WEB_URL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GUILD_SETTINGS_FILE",
        "CALENDAR_SNAPSHOT_FILE",
    ):
        env_val = os.environ.get(key)
        if env_val is not None:
            values[key] = env_val

    errors: list[str] = []

    discord_token = values.get("DISCORD_TOKEN", "").strip()
    if not discord_token or discord_token == "your_discord_bot_token_here":
        errors.append("Missing DISCORD_TOKEN (set your Discord Bot Token in .env)")

    discord_guild_id = None
    try:
        discord_guild_id = _parse_optional_int(values.get("DISCORD_GUILD_ID"), "DISCORD_GUILD_ID")
    except ConfigError as exc:
        errors.append(str(exc))

    discord_debug_user_id = None
    try:
        discord_debug_user_id = _parse_optional_int(
            values.get("DISCORD_DEBUG_USER_ID"),
            "DISCORD_DEBUG_USER_ID",
        )
    except ConfigError as exc:
        errors.append(str(exc))

    raw_cal_id = values.get("GOOGLE_CALENDAR_ID", "").strip()
    if raw_cal_id == "your_calendar_id@group.calendar.google.com":
        raw_cal_id = ""
    google_calendar_id = raw_cal_id or None

    google_service_account_file: Path | None = None
    if google_calendar_id is not None:
        sa_raw = (
            values.get("GOOGLE_SERVICE_ACCOUNT_FILE")
            or "credentials/google-service-account.json"
        ).strip()
        sa_path = Path(sa_raw)
        if not sa_path.is_absolute():
            sa_path = root / sa_path
        if check_files and not sa_path.is_file():
            errors.append(f"Google Service Account JSON file not found: {sa_path}")
        google_service_account_file = sa_path

    raw_ical = values.get("ICAL_URL", "").strip()
    ical_url: str | None = None
    if raw_ical and "your_calendar_id" not in raw_ical:
        try:
            ical_url = normalize_calendar_url(raw_ical)
        except ValueError as exc:
            errors.append(f"Invalid ICAL_URL: {exc}")

    if google_calendar_id is None and ical_url is None:
        errors.append(
            "Missing calendar configuration: set GOOGLE_CALENDAR_ID (with Service Account JSON) "
            "or ICAL_URL (read-only public calendar) in .env"
        )

    calendar_web_url = values.get("CALENDAR_WEB_URL", "").strip() or None
    gemini_api_key = values.get("GEMINI_API_KEY", "").strip() or None
    gemini_model = (values.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    settings_raw = (values.get("GUILD_SETTINGS_FILE") or "data/guild_settings.json").strip()
    guild_settings_file = Path(settings_raw)
    if not guild_settings_file.is_absolute():
        guild_settings_file = root / guild_settings_file

    snapshot_raw = (values.get("CALENDAR_SNAPSHOT_FILE") or "data/calendar_snapshot.json").strip()
    calendar_snapshot_file = Path(snapshot_raw)
    if not calendar_snapshot_file.is_absolute():
        calendar_snapshot_file = root / calendar_snapshot_file

    if errors:
        raise ConfigError("Configuration validation failed:\n- " + "\n- ".join(errors))

    return BotConfig(
        discord_token=discord_token,
        discord_guild_id=discord_guild_id,
        google_calendar_id=google_calendar_id,
        google_service_account_file=google_service_account_file,
        ical_url=ical_url,
        calendar_web_url=calendar_web_url,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        guild_settings_file=guild_settings_file,
        calendar_snapshot_file=calendar_snapshot_file,
        discord_debug_user_id=discord_debug_user_id,
    )
