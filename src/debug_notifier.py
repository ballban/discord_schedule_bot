"""Startup log buffering and Discord embed builders for debug notifications."""

from __future__ import annotations

import logging
import traceback
from collections import deque
from datetime import datetime

import discord

DEFAULT_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
MAX_EMBED_TITLE_LEN = 256
MAX_EMBED_FIELD_LEN = 1024
MAX_ERROR_TYPE_LEN = 256
MAX_ERROR_MESSAGE_LEN = 500
MAX_ERROR_DETAILS_LEN = 500
MAX_CODE_BLOCK_BODY_LEN = 3500


def _sanitize_code_block(text: str) -> str:
    """Prevent triple backticks inside text from closing Discord markdown fences."""
    return text.replace("```", "`\u200b``")


def truncate_tail(text: str, max_len: int, marker: str = "... (truncated)\n") -> tuple[str, bool]:
    """Keep the trailing max_len characters of text when it exceeds the limit."""
    if len(text) <= max_len:
        return text, False
    budget = max(0, max_len - len(marker))
    tail = text[-budget:] if budget > 0 else ""
    return f"{marker}{tail}", True


class StartupLogBuffer(logging.Handler):
    """In-memory bounded logging handler capturing startup log lines for debug DM delivery."""

    def __init__(self, max_lines: int = 60, fmt: str = DEFAULT_LOG_FORMAT) -> None:
        super().__init__(level=logging.INFO)
        self._lines: deque[str] = deque(maxlen=max_lines)
        self.setFormatter(logging.Formatter(fmt))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._lines.append(self.format(record))
        except Exception:
            self.handleError(record)

    def get_text(self) -> str:
        """Return captured log lines joined by newlines."""
        return "\n".join(self._lines)

    def clear(self) -> None:
        """Discard all buffered lines."""
        self._lines.clear()


def format_exception_details(exc: BaseException) -> str:
    """Format an exception and its full traceback into readable text."""
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip()


def build_startup_log_embed(
    log_text: str,
    timestamp: datetime,
    version_label: str | None = None,
) -> discord.Embed:
    """Build a Discord embed containing recent startup log lines."""
    content = log_text.strip() or "(No startup logs captured.)"
    safe_content = _sanitize_code_block(content)
    body, _truncated = truncate_tail(safe_content, MAX_CODE_BLOCK_BODY_LEN)
    title = f"🚀 Bot Started ({version_label})" if version_label else "🚀 Bot Started"
    embed = discord.Embed(
        title=title[:MAX_EMBED_TITLE_LEN],
        description=f"```log\n{body}\n```",
        color=discord.Color.blurple(),
        timestamp=timestamp,
    )
    return embed


def build_error_embed(
    context: str,
    exc: BaseException,
    timestamp: datetime,
    extra: str | None = None,
    suppressed_count: int = 0,
) -> tuple[discord.Embed, str | None]:
    """Build a detailed error report embed.

    Returns (embed, full_traceback_if_truncated).
    """
    full_tb = format_exception_details(exc)
    safe_tb = _sanitize_code_block(full_tb)
    tb_body, truncated = truncate_tail(safe_tb, MAX_CODE_BLOCK_BODY_LEN)

    title = f"🚨 Bot Error: {context}"[:MAX_EMBED_TITLE_LEN]
    embed = discord.Embed(
        title=title,
        description=f"```py\n{tb_body}\n```",
        color=discord.Color.red(),
        timestamp=timestamp,
    )
    embed.add_field(
        name="Error Type",
        value=f"`{type(exc).__name__[:MAX_ERROR_TYPE_LEN]}`",
        inline=True,
    )
    message_text = str(exc).strip() or "(empty message)"
    embed.add_field(
        name="Message",
        value=f"`{_sanitize_code_block(message_text)[:MAX_ERROR_MESSAGE_LEN]}`",
        inline=False,
    )
    if extra:
        embed.add_field(
            name="Details",
            value=extra[:MAX_ERROR_DETAILS_LEN],
            inline=False,
        )
    if suppressed_count > 0:
        embed.set_footer(
            text=f"Note: {suppressed_count} identical error(s) were suppressed during cooldown."
        )
    elif truncated:
        embed.set_footer(text="Full traceback attached as error_traceback.txt.")

    return embed, (full_tb if truncated else None)
