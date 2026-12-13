"""Tests for application version and build metadata resolution."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from src.version import DEFAULT_APP_VERSION, VersionInfo, get_version_info


def test_get_version_info_reads_version_file(tmp_path: Path) -> None:
    (tmp_path / "VERSION").write_text("1.2.3\n", encoding="utf-8")

    info = get_version_info(base_dir=tmp_path, env={}, allow_git=False)

    assert info.version == "1.2.3"
    assert info.commit_sha is None
    assert info.build_time is None
    assert info.short_label == "v1.2.3"
    assert info.format_for_discord() == "`v1.2.3` (`local`)"


def test_get_version_info_prefers_env_and_parses_metadata(tmp_path: Path) -> None:
    (tmp_path / "VERSION").write_text("1.0.0\n", encoding="utf-8")

    info = get_version_info(
        base_dir=tmp_path,
        env={
            "BOT_VERSION": "v2.4.0",
            "BOT_COMMIT_SHA": "abcdef1234567890",
            "BOT_BUILD_TIME": "2026-12-13T08:30:00Z",
        },
        allow_git=False,
    )

    assert info.version == "2.4.0"
    assert info.commit_sha == "abcdef1"
    assert info.build_time == datetime(2026, 12, 13, 8, 30, tzinfo=timezone.utc)
    assert info.short_label == "v2.4.0 (abcdef1)"
    expected_unix = int(datetime(2026, 12, 13, 8, 30, tzinfo=timezone.utc).timestamp())
    assert info.format_for_discord() == f"`v2.4.0` (`abcdef1`)\nBuilt <t:{expected_unix}:R>"


def test_get_version_info_ignores_unknown_and_invalid_build_time(tmp_path: Path) -> None:
    info = get_version_info(
        base_dir=tmp_path,
        env={
            "BOT_COMMIT_SHA": "unknown",
            "BOT_BUILD_TIME": "not-a-timestamp",
        },
        allow_git=False,
    )

    assert info.version == DEFAULT_APP_VERSION
    assert info.commit_sha is None
    assert info.build_time is None


def test_version_info_short_label_and_discord_formatting() -> None:
    info = VersionInfo(version="1.0.0", commit_sha="f8c5cc2")

    assert info.short_label == "v1.0.0 (f8c5cc2)"
    assert info.format_for_discord() == "`v1.0.0` (`f8c5cc2`)"
