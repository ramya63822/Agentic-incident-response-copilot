"""Payment-log location, size-based rotation and rotation-aware tailing.

Writer (``payment_api``): :class:`SafeRotatingFileHandler` rolls
``payment_api.log`` over to ``payment_api.log.1`` (``.1`` -> ``.2`` ...) when
it reaches ``IRC_LOG_ROTATE_BYTES`` and keeps ``IRC_LOG_BACKUP_COUNT`` old
files, so disk use is bounded by about ``ROTATE_BYTES * (BACKUP_COUNT + 1)``.

Readers (``GET /logs`` and the dashboard's local-file mode) use
:func:`tail_lines`, which continues into the rotated files when the current
file does not hold enough lines. Right after a rollover the recent detection
window therefore still contains the lines that were just moved to ``.1``.
"""

from __future__ import annotations

import logging.handlers
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_FILE_NAME = "payment_api.log"

DEFAULT_ROTATE_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 3
TAIL_BLOCK_BYTES = 64 * 1024
# Upper bound on rotated files a reader looks for (writers keep fewer).
MAX_ROTATED_FILES = 100


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value >= minimum else default


def payment_log_dir() -> Path:
    """``IRC_LOG_DIR`` or ``<project>/data/logs``."""
    raw = os.getenv("IRC_LOG_DIR", "").strip()
    return Path(raw) if raw else BASE_DIR / "data" / "logs"


def payment_log_file() -> Path:
    return payment_log_dir() / LOG_FILE_NAME


def rotation_settings() -> tuple[int, int]:
    """``(max_bytes, backup_count)``; ``IRC_LOG_ROTATE_BYTES=0`` disables
    rotation (the original unbounded behaviour)."""
    return (
        _env_int("IRC_LOG_ROTATE_BYTES", DEFAULT_ROTATE_BYTES, minimum=0),
        _env_int("IRC_LOG_BACKUP_COUNT", DEFAULT_BACKUP_COUNT, minimum=1),
    )


class SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating handler that never loses a record because rotation failed.

    On Windows a rename fails while another process (the dashboard) has the
    file open. The stock handler then drops the record; this one keeps
    writing to the current file and retries the rollover on a later record.
    """

    def doRollover(self) -> None:  # noqa: N802 - logging API
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                self.stream = self._open()


def log_file_family(path: Path) -> list[Path]:
    """``path`` followed by its existing rotated files, newest first."""
    family = [path]
    for index in range(1, MAX_ROTATED_FILES + 1):
        rotated = path.with_name(f"{path.name}.{index}")
        if not rotated.exists():
            break
        family.append(rotated)
    return family


def _tail_one(path: Path, max_lines: int, max_bytes: int) -> tuple[list[bytes], int, bool]:
    """Read complete lines from the end of one file.

    Returns ``(lines, bytes_read, reached_start)``; when the read stops
    before the start of the file, the first (possibly partial) line is
    dropped.
    """
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return [], 0, True
    with handle:
        handle.seek(0, os.SEEK_END)
        end = handle.tell()
        position = end
        data = b""
        while position > 0 and data.count(b"\n") <= max_lines:
            if end - position >= max_bytes:
                break
            step = min(TAIL_BLOCK_BYTES, position, max_bytes - (end - position))
            position -= step
            handle.seek(position)
            data = handle.read(step) + data

    lines = data.splitlines()
    reached_start = position == 0
    if not reached_start and lines:
        lines = lines[1:]  # may start mid-record
    return lines, end - position, reached_start


def tail_lines(path: Path, max_lines: int, max_bytes: int) -> tuple[list[str], bool]:
    """Return up to ``max_lines`` most recent lines of ``path`` and, when
    needed, its rotated files, reading at most ``max_bytes`` in total.

    The flag is true when older lines exist but were cut off by the byte
    limit.
    """
    collected: list[bytes] = []
    budget = max_bytes
    truncated = False

    for current in log_file_family(path):
        wanted = max_lines - len(collected)
        if wanted <= 0:
            break
        if budget <= 0:
            truncated = current.exists() and current.stat().st_size > 0
            break
        lines, used, reached_start = _tail_one(current, wanted, budget)
        budget -= used
        collected = lines[-wanted:] + collected
        if not reached_start:
            truncated = len(lines) < wanted
            break

    text = [line.decode("utf-8", errors="replace") for line in collected]
    return text[-max_lines:], truncated
