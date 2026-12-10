"""Read Payment API logs and detect recent incidents."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from incident_copilot.config import DetectionSettings, get_detection_settings
from incident_copilot.incident_detector import detect_incident
from incident_copilot.log_events import parse_timestamp
from incident_copilot.signal_detector import detect_multi_signal_incident

BASE_DIR = Path(__file__).resolve().parent.parent
PAYMENT_LOG_FILE = BASE_DIR / "data" / "logs" / "payment_api.log"

SAMPLE_ALERT_LOGS = """\
2026-10-27T10:15:18Z ERROR payment-api request failed status=500 route=/charge request_id=req-1001
2026-10-27T10:15:19Z ERROR payment-api database connection timeout request_id=req-1002
2026-10-27T10:15:26Z ERROR payment-api request failed status=500 route=/charge request_id=req-1003
"""


def load_payment_api_logs() -> str:
    """Read logs written by the simulated Payment API."""
    if not PAYMENT_LOG_FILE.exists():
        return ""

    return PAYMENT_LOG_FILE.read_text(encoding="utf-8")


def filter_recent_lines(
    log_text: str,
    lookback_seconds: int | None = None,
    now: datetime | None = None,
) -> str:
    """Keep timestamped lines, optionally only those within the lookback.

    Lines without a parseable timestamp are dropped.
    """
    if lookback_seconds is not None and lookback_seconds < 1:
        raise ValueError("lookback_seconds must be at least 1")

    cutoff = None
    if lookback_seconds is not None:
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(
            seconds=lookback_seconds
        )

    recent_lines = []
    for line in log_text.splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) < 3:
            continue
        timestamp = parse_timestamp(parts[0])
        if timestamp is None:
            continue
        if cutoff is None or timestamp >= cutoff:
            recent_lines.append(line)

    return "\n".join(recent_lines)


def check_for_incident(
    log_text: str = SAMPLE_ALERT_LOGS,
    error_threshold: int = 3,
    window_seconds: int = 60,
    lookback_seconds: int | None = None,
) -> dict | None:
    """Detect repeated errors, optionally restricting logs to a recent window.

    This is the original single-signal rule, kept for compatibility.
    """
    return detect_incident(
        filter_recent_lines(log_text, lookback_seconds),
        error_threshold=error_threshold,
        window_seconds=window_seconds,
    )


def check_for_incident_signals(
    log_text: str = SAMPLE_ALERT_LOGS,
    settings: DetectionSettings | None = None,
    lookback_seconds: int | None = None,
    now: datetime | None = None,
) -> dict | None:
    """Detect incidents using every configured signal.

    ``lookback_seconds`` defaults to ``settings.lookback_seconds`` only when
    reading live logs; pass it explicitly to restrict sample data.
    """
    settings = settings or get_detection_settings()
    return detect_multi_signal_incident(
        filter_recent_lines(log_text, lookback_seconds, now=now),
        settings=settings,
    )
