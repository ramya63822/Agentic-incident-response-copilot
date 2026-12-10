"""Multi-signal, rule-based incident detection.

Signals evaluated over timestamped logs:

* ``error_burst``    - N or more ERROR/CRITICAL/FATAL lines within a window
                       (the original prototype rule, delegated to
                       :func:`incident_copilot.incident_detector.detect_incident`).
* ``latency_breach`` - N or more requests with ``latency_ms`` at or above a
                       threshold within a window.
* ``error_rate``     - the share of failed requests (status >= 500) in the
                       latest window meets a threshold, with a minimum
                       request count to avoid noisy small samples.

All thresholds come from :class:`incident_copilot.config.DetectionSettings`.
"""

from __future__ import annotations

from datetime import timedelta

from incident_copilot.config import DetectionSettings, get_detection_settings
from incident_copilot.incident_detector import detect_incident
from incident_copilot.log_events import LogEvent, parse_log_text
from incident_copilot.technical_classifier import SEVERITY_ORDER, classify_technical

SIGNAL_ERROR_BURST = "error_burst"
SIGNAL_LATENCY_BREACH = "latency_breach"
SIGNAL_ERROR_RATE = "error_rate"


def _latest_window(
    events: list[LogEvent], window_seconds: int
) -> list[LogEvent]:
    """Return the events within ``window_seconds`` of the newest event."""
    if not events:
        return []
    cutoff = events[-1].timestamp - timedelta(seconds=window_seconds)
    return [event for event in events if event.timestamp >= cutoff]


def _densest_window(
    events: list[LogEvent], window_seconds: int, minimum: int
) -> list[LogEvent] | None:
    """Return the latest sliding window holding at least ``minimum`` events."""
    window = timedelta(seconds=window_seconds)
    left = 0
    found: list[LogEvent] | None = None
    for right, current in enumerate(events):
        while current.timestamp - events[left].timestamp > window:
            left += 1
        if right - left + 1 >= minimum:
            found = events[left:right + 1]
    return found


def _service_label(events: list[LogEvent]) -> str:
    services = sorted({event.service for event in events})
    return services[0] if len(services) == 1 else "multiple services"


def detect_error_burst(
    log_text: str, settings: DetectionSettings
) -> dict | None:
    """Wrap the original error-threshold rule as a signal."""
    incident = detect_incident(
        log_text,
        error_threshold=settings.error_threshold,
        window_seconds=settings.error_window_seconds,
    )
    if incident is None:
        return None
    return {
        "signal": SIGNAL_ERROR_BURST,
        "service": incident["service"],
        "value": incident["error_count"],
        "threshold": settings.error_threshold,
        "window_seconds": settings.error_window_seconds,
        "description": incident["description"],
        "critical": incident["severity"] == "Critical",
        "evidence": incident["evidence"],
        "first_seen": incident["first_seen"],
        "last_seen": incident["last_seen"],
    }


def detect_latency_breach(
    events: list[LogEvent], settings: DetectionSettings
) -> dict | None:
    """Detect repeated slow requests within the configured window."""
    slow = [
        event
        for event in events
        if event.latency_ms is not None
        and event.latency_ms >= settings.latency_threshold_ms
    ]
    window = _densest_window(
        slow, settings.error_window_seconds, settings.latency_breach_count
    )
    if window is None:
        return None
    peak = max(event.latency_ms or 0.0 for event in window)
    return {
        "signal": SIGNAL_LATENCY_BREACH,
        "service": _service_label(window),
        "value": len(window),
        "threshold": settings.latency_breach_count,
        "window_seconds": settings.error_window_seconds,
        "description": (
            f"{len(window)} request(s) at or above "
            f"{settings.latency_threshold_ms:g} ms within "
            f"{settings.error_window_seconds} seconds "
            f"(peak {peak:g} ms)."
        ),
        "critical": False,
        "peak_latency_ms": peak,
        "evidence": [event.line for event in window],
        "first_seen": window[0].timestamp.isoformat(),
        "last_seen": window[-1].timestamp.isoformat(),
    }


def detect_error_rate(
    events: list[LogEvent], settings: DetectionSettings
) -> dict | None:
    """Detect a high failed-request ratio in the latest window."""
    requests = [event for event in events if event.is_request]
    window = _latest_window(requests, settings.error_window_seconds)
    if len(window) < settings.error_rate_min_requests:
        return None
    failed = [
        event for event in window
        if event.status_code is not None and event.status_code >= 500
    ]
    rate = len(failed) / len(window)
    if not failed or rate < settings.error_rate_threshold:
        return None
    return {
        "signal": SIGNAL_ERROR_RATE,
        "service": _service_label(failed),
        "value": round(rate, 4),
        "threshold": settings.error_rate_threshold,
        "window_seconds": settings.error_window_seconds,
        "description": (
            f"{len(failed)} of {len(window)} request(s) failed "
            f"({rate:.0%}) within {settings.error_window_seconds} seconds."
        ),
        "critical": False,
        "failed_requests": len(failed),
        "total_requests": len(window),
        "evidence": [event.line for event in failed],
        "first_seen": window[0].timestamp.isoformat(),
        "last_seen": window[-1].timestamp.isoformat(),
    }


def detect_signals(
    log_text: str, settings: DetectionSettings | None = None
) -> list[dict]:
    """Evaluate every detection signal and return those that fired."""
    settings = settings or get_detection_settings()
    events = parse_log_text(log_text)
    candidates = (
        detect_error_burst(log_text, settings),
        detect_latency_breach(events, settings),
        detect_error_rate(events, settings),
    )
    return [signal for signal in candidates if signal is not None]


def assess_severity(signals: list[dict]) -> str:
    """Derive severity from the fired signals.

    * Critical - any CRITICAL/FATAL evidence, or all three signals fired.
    * High     - an error burst or error-rate signal fired, or two signals.
    * Medium   - latency degradation alone.
    """
    names = {signal["signal"] for signal in signals}
    if any(signal.get("critical") for signal in signals) or len(names) >= 3:
        return "Critical"
    if names & {SIGNAL_ERROR_BURST, SIGNAL_ERROR_RATE} or len(names) >= 2:
        return "High"
    return "Medium"


def combine_severity(signal_severity: str, category_severity: str) -> str:
    """Return the stricter of signal-based and category-based severity."""
    ranks = {level: rank for rank, level in enumerate(SEVERITY_ORDER)}
    return max(
        (signal_severity, category_severity),
        key=lambda level: ranks.get(level, -1),
    )


def detect_multi_signal_incident(
    log_text: str, settings: DetectionSettings | None = None
) -> dict | None:
    """Combine fired signals into one incident candidate.

    The returned dict is compatible with
    :func:`incident_copilot.incident_store.record_incident` and adds
    ``signals`` and ``technical_classification``.
    """
    settings = settings or get_detection_settings()
    signals = detect_signals(log_text, settings)
    if not signals:
        return None

    evidence: list[str] = []
    seen: set[str] = set()
    for signal in signals:
        for line in signal["evidence"]:
            if line not in seen:
                seen.add(line)
                evidence.append(line)
    evidence.sort()  # ISO timestamps prefix every line.
    evidence = evidence[-settings.max_evidence_lines:]

    services = sorted({signal["service"] for signal in signals})
    service = services[0] if len(services) == 1 else "multiple services"

    technical = classify_technical(
        evidence, latency_threshold_ms=settings.latency_threshold_ms
    )
    category_label = technical["category"].replace("_", " ")
    signal_names = [signal["signal"] for signal in signals]

    error_count = sum(
        1 for line in evidence
        if any(f" {level} " in f" {line} " for level in ("ERROR", "CRITICAL", "FATAL"))
    )

    return {
        "title": f"{category_label.capitalize()} signals detected in {service}",
        "severity": combine_severity(
            assess_severity(signals), technical["severity"]
        ),
        "service": service,
        "error_count": error_count,
        "window_seconds": settings.error_window_seconds,
        "description": " ".join(signal["description"] for signal in signals),
        "evidence": evidence,
        "first_seen": min(signal["first_seen"] for signal in signals),
        "last_seen": max(signal["last_seen"] for signal in signals),
        "signals": signals,
        "signal_names": signal_names,
        "technical_classification": technical,
    }
