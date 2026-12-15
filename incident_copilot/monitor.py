"""Read Payment API logs and detect recent incidents."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from incident_copilot.config import DetectionSettings, get_detection_settings
from incident_copilot.incident_detector import detect_incident
from incident_copilot.log_events import parse_timestamp
from incident_copilot.log_files import payment_log_file, tail_lines
from incident_copilot.security import (
    ALLOW_INSECURE_URL_ENV,
    API_TOKEN_ENV,
    get_api_token,
    redact_url,
    token_may_be_sent_to,
)
from incident_copilot.signal_detector import detect_multi_signal_incident

BASE_DIR = Path(__file__).resolve().parent.parent
PAYMENT_LOG_FILE = payment_log_file()  # IRC_LOG_DIR or data/logs

# Local-file reads are bounded: detection only looks at the last
# IRC_LOOKBACK_SECONDS, so the most recent lines are enough.
DEFAULT_LOCAL_LOG_MAX_LINES = 20_000
DEFAULT_LOCAL_LOG_MAX_BYTES = 8 * 1024 * 1024

SAMPLE_ALERT_LOGS = """\
2026-10-27T10:15:18Z ERROR payment-api request failed status=500 route=/charge request_id=req-1001
2026-10-27T10:15:19Z ERROR payment-api database connection timeout request_id=req-1002
2026-10-27T10:15:26Z ERROR payment-api request failed status=500 route=/charge request_id=req-1003
"""


PAYMENT_LOG_URL_ENV = "IRC_PAYMENT_LOG_URL"
DEFAULT_LOG_FETCH_TIMEOUT_SECONDS = 5.0
DEFAULT_LOG_FETCH_MAX_BYTES = 4 * 1024 * 1024


class LogSourceError(RuntimeError):
    """The configured remote log source could not be read.

    Messages name the URL without credentials or query and never include
    the API token.
    """


class _NoRedirect(HTTPRedirectHandler):
    """Refuse redirects so the token is never sent to another location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _env_number(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def payment_log_source() -> str:
    """Describe where logs are read from (safe to display)."""
    url = os.getenv(PAYMENT_LOG_URL_ENV, "").strip()
    if url:
        return f"HTTP {redact_url(url)}"
    return f"local file {PAYMENT_LOG_FILE}"


def fetch_remote_logs(url: str, opener=None) -> str:
    """Fetch log text from the payment API's ``GET /logs`` endpoint.

    Raises :class:`LogSourceError` for configuration, network, HTTP and
    size failures so callers never mistake an outage for "no errors".
    """
    safe_url = redact_url(url)
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise LogSourceError(f"{PAYMENT_LOG_URL_ENV} is not a valid URL.") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LogSourceError(
            f"{PAYMENT_LOG_URL_ENV} must be an http(s) URL, got {safe_url}."
        )
    if parts.username or parts.password:
        raise LogSourceError(
            f"{PAYMENT_LOG_URL_ENV} must not contain credentials; "
            f"set {API_TOKEN_ENV} instead."
        )
    if not token_may_be_sent_to(url):
        raise LogSourceError(
            f"Refusing to send the API token over plain HTTP to {safe_url}. "
            f"Use https, or set {ALLOW_INSECURE_URL_ENV}=true for a private "
            "network."
        )
    token = get_api_token()
    if token is None:
        raise LogSourceError(
            f"{PAYMENT_LOG_URL_ENV} is set but {API_TOKEN_ENV} is missing or "
            "shorter than 16 characters."
        )

    timeout = _env_number(
        "IRC_PAYMENT_LOG_TIMEOUT_SECONDS", DEFAULT_LOG_FETCH_TIMEOUT_SECONDS
    )
    max_bytes = int(
        _env_number("IRC_PAYMENT_LOG_MAX_BYTES", DEFAULT_LOG_FETCH_MAX_BYTES)
    )
    request = Request(url, headers={"Accept": "text/plain"}, method="GET")
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    opener = opener or build_opener(_NoRedirect)

    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise LogSourceError(
                f"Log endpoint {safe_url} rejected the API token "
                f"(HTTP {exc.code}). Check that {API_TOKEN_ENV} matches on "
                "both services."
            ) from None
        raise LogSourceError(
            f"Log endpoint {safe_url} returned HTTP {exc.code}."
        ) from None
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LogSourceError(
            f"Could not reach log endpoint {safe_url}: {reason}."
        ) from None

    if len(body) > max_bytes:
        raise LogSourceError(
            f"Log response from {safe_url} exceeded {max_bytes} bytes; lower "
            "the lines= parameter or raise IRC_PAYMENT_LOG_MAX_BYTES."
        )
    return body.decode("utf-8", errors="replace")


def load_payment_api_logs() -> str:
    """Read logs written by the simulated Payment API.

    With ``IRC_PAYMENT_LOG_URL`` set, logs come from the API's authenticated
    ``GET /logs`` endpoint (raises :class:`LogSourceError` on failure);
    otherwise from the most recent lines of the local log file, including
    its rotated files right after a rotation ("" when there are none).
    """
    url = os.getenv(PAYMENT_LOG_URL_ENV, "").strip()
    if url:
        return fetch_remote_logs(url)

    lines, _ = tail_lines(
        PAYMENT_LOG_FILE,
        int(_env_number("IRC_MONITOR_MAX_LOG_LINES", DEFAULT_LOCAL_LOG_MAX_LINES)),
        int(_env_number("IRC_MONITOR_MAX_LOG_BYTES", DEFAULT_LOCAL_LOG_MAX_BYTES)),
    )
    return "\n".join(lines) + "\n" if lines else ""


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
