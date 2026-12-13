"""Application version and Docker/Git build metadata helpers."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_APP_VERSION = "1.0.0"


def _normalize_version(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:].strip()
    return cleaned or DEFAULT_APP_VERSION


def _parse_build_time(raw: str | None) -> datetime | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _read_git_short_sha(repo_root: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.strip()
    return sha[:7] if sha else None


@dataclass(frozen=True, slots=True)
class VersionInfo:
    """Resolved runtime version and optional build metadata."""

    version: str
    commit_sha: str | None = None
    build_time: datetime | None = None

    @property
    def short_label(self) -> str:
        """Return a concise single-line label for logs."""
        if self.commit_sha:
            return f"v{self.version} ({self.commit_sha})"
        return f"v{self.version}"

    def format_for_discord(self) -> str:
        """Format version and optional build timestamp for Discord embeds."""
        sha_label = self.commit_sha or "local"
        text = f"`v{self.version}` (`{sha_label}`)"
        if self.build_time is not None:
            build_unix = int(self.build_time.timestamp())
            text = f"{text}\nBuilt <t:{build_unix}:R>"
        return text


def get_version_info(
    base_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    allow_git: bool = True,
) -> VersionInfo:
    """Load version from env or VERSION file, plus optional commit SHA and build time."""
    root = (base_dir or Path(__file__).resolve().parent.parent).resolve()
    environ = env if env is not None else os.environ

    raw_version = (environ.get("BOT_VERSION") or "").strip()
    if not raw_version:
        version_file = root / "VERSION"
        if version_file.is_file():
            raw_version = version_file.read_text(encoding="utf-8").strip()
    version = _normalize_version(raw_version or DEFAULT_APP_VERSION)

    raw_sha = (environ.get("BOT_COMMIT_SHA") or "").strip()
    commit_sha: str | None = None
    if raw_sha and raw_sha.lower() != "unknown":
        commit_sha = raw_sha[:7]
    elif allow_git:
        commit_sha = _read_git_short_sha(root)

    build_time = _parse_build_time(environ.get("BOT_BUILD_TIME"))

    return VersionInfo(
        version=version,
        commit_sha=commit_sha,
        build_time=build_time,
    )
