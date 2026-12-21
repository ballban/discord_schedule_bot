"""Tests for environment configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import ConfigError, load_config, parse_reminder_time


def test_load_config_service_account_and_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "DISCORD_TOKEN",
        "DISCORD_GUILD_ID",
        "DISCORD_DEBUG_USER_ID",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "ICAL_URL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GUILD_SETTINGS_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    sa_file = tmp_path / "credentials" / "sa.json"
    sa_file.parent.mkdir(parents=True)
    sa_file.write_text("{}", encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DISCORD_TOKEN=test-token-123",
                "DISCORD_GUILD_ID=111222333",
                "DISCORD_DEBUG_USER_ID=999888777",
                "GOOGLE_CALENDAR_ID=study@group.calendar.google.com",
                "GOOGLE_SERVICE_ACCOUNT_FILE=credentials/sa.json",
                "GEMINI_API_KEY=gemini-key-xyz",
                "GEMINI_MODEL=gemini-2.5-flash",
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(env_path=env_file, base_dir=tmp_path)
    assert cfg.discord_token == "test-token-123"
    assert cfg.discord_guild_id == 111222333
    assert cfg.discord_debug_user_id == 999888777
    assert cfg.has_service_account is True
    assert cfg.google_calendar_id == "study@group.calendar.google.com"
    assert cfg.google_service_account_file == sa_file
    assert cfg.gemini_api_key == "gemini-key-xyz"
    assert cfg.gemini_model == "gemini-2.5-flash"


def test_load_config_ical_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "DISCORD_TOKEN",
        "DISCORD_GUILD_ID",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "ICAL_URL",
        "GEMINI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DISCORD_TOKEN=test-token-123",
                "ICAL_URL=https://calendar.google.com/calendar/embed?src=study@group.calendar.google.com",
            ]
        ),
        encoding="utf-8",
    )

    cfg = load_config(env_path=env_file, base_dir=tmp_path)
    assert cfg.has_service_account is False
    assert (
        cfg.ical_url
        == "https://calendar.google.com/calendar/ical/study%40group.calendar.google.com/public/basic.ics"
    )


def test_load_config_requires_token_and_calendar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "DISCORD_TOKEN",
        "DISCORD_GUILD_ID",
        "DISCORD_DEBUG_USER_ID",
        "GOOGLE_CALENDAR_ID",
        "GOOGLE_SERVICE_ACCOUNT_FILE",
        "ICAL_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "DISCORD_GUILD_ID=not-a-number\nDISCORD_DEBUG_USER_ID=also-invalid\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError) as exc_info:
        load_config(env_path=env_file, base_dir=tmp_path)

    msg = str(exc_info.value)
    assert "DISCORD_TOKEN" in msg
    assert "DISCORD_GUILD_ID" in msg
    assert "DISCORD_DEBUG_USER_ID" in msg
    assert "calendar configuration" in msg


def test_parse_reminder_time() -> None:
    assert parse_reminder_time("09:30") == (9, 30)
    assert parse_reminder_time("23:59") == (23, 59)

    with pytest.raises(ValueError):
        parse_reminder_time("25:00")
    with pytest.raises(ValueError):
        parse_reminder_time("invalid")
