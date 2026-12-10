from incident_copilot.config import DetectionSettings
from incident_copilot.signal_detector import (
    assess_severity,
    detect_multi_signal_incident,
    detect_signals,
)

SETTINGS = DetectionSettings(
    error_threshold=3,
    error_window_seconds=60,
    latency_threshold_ms=1000,
    latency_breach_count=3,
    error_rate_threshold=0.5,
    error_rate_min_requests=4,
)


def _line(second: int, level: str, message: str) -> str:
    return f"2026-10-27T10:00:{second:02d}Z {level} payment-api {message}"


def test_error_burst_matches_original_rule():
    logs = "\n".join(
        _line(s, "ERROR", "request failed status=500") for s in (1, 20, 45)
    )

    incident = detect_multi_signal_incident(logs, SETTINGS)

    assert incident is not None
    assert "error_burst" in incident["signal_names"]
    assert incident["error_count"] == 3
    assert incident["service"] == "payment-api"
    assert incident["severity"] == "High"


def test_latency_breach_without_errors_is_medium():
    logs = "\n".join(
        _line(s, "WARNING", f"request completed slowly status=200 latency_ms={ms}")
        for s, ms in ((1, 1500), (5, 1600), (9, 2100))
    )

    incident = detect_multi_signal_incident(logs, SETTINGS)

    assert incident is not None
    assert incident["signal_names"] == ["latency_breach"]
    assert incident["severity"] == "Medium"
    assert incident["signals"][0]["peak_latency_ms"] == 2100
    # Latency alone is a symptom, not a failure category.
    technical = incident["technical_classification"]
    assert technical["category"] == "unknown"
    assert technical["symptoms"][0]["symptom"] == "high_latency"


def test_fast_requests_do_not_trigger_latency():
    logs = "\n".join(
        _line(s, "INFO", "request completed status=200 latency_ms=20")
        for s in range(1, 10)
    )

    assert detect_signals(logs, SETTINGS) == []


def test_error_rate_requires_minimum_sample():
    small = "\n".join([
        _line(1, "ERROR", "request failed status=500"),
        _line(2, "INFO", "request completed status=200"),
    ])
    assert not any(
        s["signal"] == "error_rate" for s in detect_signals(small, SETTINGS)
    )


def test_error_rate_fires_on_high_failure_ratio():
    logs = "\n".join([
        _line(1, "INFO", "request completed status=200"),
        _line(2, "ERROR", "upstream ledger dependency timed out status=504"),
        _line(3, "ERROR", "upstream ledger dependency timed out status=504"),
        _line(4, "INFO", "request completed status=200"),
    ])

    signals = {s["signal"]: s for s in detect_signals(logs, SETTINGS)}

    assert signals["error_rate"]["value"] == 0.5
    assert signals["error_rate"]["failed_requests"] == 2
    assert "error_burst" not in signals  # only two errors


def test_multiple_signals_combine_and_deduplicate_evidence():
    logs = "\n".join(
        _line(s, "ERROR", "database connection timeout status=500 latency_ms=5000")
        for s in (1, 2, 3, 4)
    )

    incident = detect_multi_signal_incident(logs, SETTINGS)

    assert set(incident["signal_names"]) == {
        "error_burst", "latency_breach", "error_rate",
    }
    assert incident["severity"] == "Critical"
    assert len(incident["evidence"]) == 4
    assert (
        incident["technical_classification"]["category"]
        == "database_failure"
    )


def test_evidence_is_capped():
    settings = DetectionSettings(max_evidence_lines=2)
    logs = "\n".join(
        _line(s, "ERROR", "request failed status=500") for s in range(1, 6)
    )

    incident = detect_multi_signal_incident(logs, settings)

    assert len(incident["evidence"]) == 2
    assert incident["evidence"][-1].startswith("2026-10-27T10:00:05Z")


def test_no_signals_returns_none():
    assert detect_multi_signal_incident("", SETTINGS) is None


def test_severity_rules():
    assert assess_severity([{"signal": "latency_breach"}]) == "Medium"
    assert assess_severity([{"signal": "error_rate"}]) == "High"
    assert assess_severity(
        [{"signal": "error_burst", "critical": True}]
    ) == "Critical"


def test_category_severity_escalates_incident():
    # Two errors only (no burst); error rate fires -> High by signals,
    # but resource exhaustion is Critical by category.
    logs = "\n".join([
        _line(1, "INFO", "request completed status=200"),
        _line(2, "ERROR", "connection pool exhausted status=500"),
        _line(3, "ERROR", "connection pool exhausted status=500"),
        _line(4, "INFO", "request completed status=200"),
    ])

    incident = detect_multi_signal_incident(logs, SETTINGS)

    assert incident["signal_names"] == ["error_rate"]
    assert incident["technical_classification"]["category"] == "resource_exhaustion"
    assert incident["severity"] == "Critical"
    assert incident["title"].startswith("Resource exhaustion")


def test_combine_severity_takes_stricter_value():
    from incident_copilot.signal_detector import combine_severity

    assert combine_severity("Medium", "High") == "High"
    assert combine_severity("Critical", "Low") == "Critical"
    assert combine_severity("High", "Unknown") == "High"
