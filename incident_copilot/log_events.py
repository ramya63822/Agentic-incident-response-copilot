"""Structured parsing of timestamped service log lines.

Expected format (as written by ``payment_api.py``)::

    <ISO-8601 timestamp> <LEVEL> <service> <message with key=value fields>

Lines that do not match are skipped by :func:`parse_log_text`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

LOG_LINE_PATTERN = re.compile(
    r"^(?P<timestamp>\S+)\s+"
    r"(?P<level>[A-Z]+)\s+"
    r"(?P<service>\S+)\s+"
    r"(?P<message>.*)$"
)

FIELD_PATTERN = re.compile(r"(?P<key>[a-z_]+)=(?P<value>[^\s]+)")

ERROR_LEVELS = frozenset({"ERROR", "CRITICAL", "FATAL"})
CRITICAL_LEVELS = frozenset({"CRITICAL", "FATAL"})


@dataclass(frozen=True)
class LogEvent:
    """A single parsed log line."""

    timestamp: datetime
    level: str
    service: str
    message: str
    line: str
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def is_error(self) -> bool:
        return self.level in ERROR_LEVELS

    @property
    def is_critical(self) -> bool:
        return self.level in CRITICAL_LEVELS

    @property
    def status_code(self) -> int | None:
        return _to_int(self.fields.get("status"))

    @property
    def latency_ms(self) -> float | None:
        value = self.fields.get("latency_ms")
        if value is None:
            return None
        try:
            return float(value)
        except ValueError:
            return None

    @property
    def is_request(self) -> bool:
        """True when the line records a completed or failed request."""
        return self.status_code is not None


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def parse_timestamp(raw: str) -> datetime | None:
    """Parse an ISO timestamp, treating naive values as UTC."""
    try:
        timestamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp


def parse_log_line(line: str) -> LogEvent | None:
    """Parse one log line, returning ``None`` when it is malformed."""
    stripped = line.strip()
    match = LOG_LINE_PATTERN.match(stripped)
    if not match:
        return None
    timestamp = parse_timestamp(match.group("timestamp"))
    if timestamp is None:
        return None
    message = match.group("message")
    fields = {
        item.group("key"): item.group("value")
        for item in FIELD_PATTERN.finditer(message)
    }
    return LogEvent(
        timestamp=timestamp,
        level=match.group("level"),
        service=match.group("service"),
        message=message,
        line=stripped,
        fields=fields,
    )


def parse_log_text(log_text: str) -> list[LogEvent]:
    """Parse all valid lines, sorted by timestamp."""
    events = [
        event
        for event in (parse_log_line(line) for line in log_text.splitlines())
        if event is not None
    ]
    events.sort(key=lambda event: event.timestamp)
    return events
