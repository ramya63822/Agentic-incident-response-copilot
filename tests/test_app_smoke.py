"""Run the Streamlit dashboard headlessly against isolated data."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from incident_copilot import incident_store, monitor

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


@pytest.fixture
def recent_incident_log(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    lines = [
        f"{(now - timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%SZ')} "
        "ERROR payment-api database connection timeout status=500 "
        "reason=simulated_failure scenario=db_timeout latency_ms=5"
        for s in (3, 2, 1)
    ]
    log_file = tmp_path / "payment_api.log"
    log_file.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", log_file)
    return log_file


def test_dashboard_renders_and_records_incident(isolated_db, recent_incident_log):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    assert not app.exception
    assert any("Incident detected" in e.value for e in app.error)

    incidents = incident_store.list_incidents()
    assert len(incidents) == 1
    assert incidents[0]["technical_category"] == "database_failure"


def test_dashboard_status_change_records_actor(isolated_db, recent_incident_log):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    incident_id = incident_store.list_incidents()[0]["id"]

    app.sidebar.text_input[0].input("alice").run()
    app.selectbox(key=f"new_status_{incident_id}").select("Acknowledged")
    app.button(key=f"FormSubmitter:status_form_{incident_id}-Update status").click().run()

    assert not app.exception
    incident = incident_store.get_incident(incident_id)
    assert incident["status"] == "Acknowledged"
    assert incident["acknowledged_by"] == "alice"
