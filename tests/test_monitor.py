
from incident_copilot.monitor import (
    SAMPLE_ALERT_LOGS,
    check_for_incident,
)


def test_monitor_detects_payment_incident():
    incident = check_for_incident()

    assert incident is not None
    assert incident["service"] == "payment-api"
    assert incident["error_count"] == 3


def test_monitor_returns_none_when_no_errors():
    logs = """\
2026-10-27T10:15:18Z INFO payment-api request completed
2026-10-27T10:15:19Z INFO payment-api request completed
"""

    assert check_for_incident(logs) is None


def test_monitor_uses_actual_supplied_logs():
    logs = """\
2026-10-27T10:15:18Z ERROR inventory-api request failed
2026-10-27T10:15:19Z ERROR inventory-api request failed
2026-10-27T10:15:20Z ERROR inventory-api request failed
"""

    incident = check_for_incident(logs)

    assert incident is not None
    assert incident["service"] == "inventory-api"


def test_signal_monitor_detects_sample_incident():
    from incident_copilot.monitor import check_for_incident_signals

    incident = check_for_incident_signals()

    assert incident is not None
    assert incident["service"] == "payment-api"
    assert "error_burst" in incident["signal_names"]
    # Two payment-route 500s and one database timeout: the classifier picks
    # payment_failure but flags the competing database evidence.
    technical = incident["technical_classification"]
    assert technical["category"] == "payment_failure"
    assert technical["ambiguous"] is True
    assert technical["categories"][1]["category"] == "database_failure"


def test_signal_monitor_respects_lookback():
    from datetime import datetime, timezone

    from incident_copilot.monitor import check_for_incident_signals

    now = datetime(2026, 10, 27, 10, 20, tzinfo=timezone.utc)

    assert check_for_incident_signals(
        SAMPLE_ALERT_LOGS, lookback_seconds=60, now=now
    ) is None
    assert check_for_incident_signals(
        SAMPLE_ALERT_LOGS, lookback_seconds=600, now=now
    ) is not None
