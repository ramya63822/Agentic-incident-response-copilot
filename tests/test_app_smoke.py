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


def test_dashboard_does_not_recreate_incident_after_resolving(
    isolated_db, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    incident_id = incident_store.list_incidents()[0]["id"]

    app.sidebar.text_input[0].input("alice").run()
    app.selectbox(key=f"new_status_{incident_id}").select("Resolved")
    app.text_input(key=f"resolution_{incident_id}").input("Pool resized")
    app.button(key=f"FormSubmitter:status_form_{incident_id}-Update status").click().run()

    assert not app.exception
    incidents = incident_store.list_incidents()
    assert [(i["id"], i["status"]) for i in incidents] == [(incident_id, "Resolved")]
    assert not any("Incident detected" in e.value for e in app.error)
    assert any(f"No new errors since incident #{incident_id}" in i.value for i in app.info)


def test_status_filter_that_hides_everything_is_not_reported_as_no_data(
    isolated_db, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    assert len(incident_store.list_incidents()) == 1

    app.sidebar.multiselect[0].set_value([]).run()

    assert not app.exception
    messages = [i.value for i in app.info]
    assert any("No saved incidents match the selected statuses" in m for m in messages)
    assert not any("No incidents have been saved yet" in m for m in messages)


def _grounded_report(fallback=False):
    from incident_copilot import investigation_graph as graph

    logs = [
        "2026-10-27T10:00:01Z ERROR payment-api database connection timeout status=500",
    ]
    state = {
        "incident": {"title": "t", "service": "payment-api"},
        "current_logs": logs,
        "retrieved_evidence": {
            "runbooks": [{"citation_id": "RB-1", "source": "payment_service.md",
                          "content": "Check pool saturation.",
                          "section": "Initial checks", "chunk_index": 0,
                          "relevance_score": 0.81}],
            "historical_incidents": [],
            "filters": {"category": "database_failure", "service": "payment-api"},
        },
    }
    state.update(graph.classify_node(state))
    if fallback:
        return graph.build_fallback_report(state, RuntimeError("GROQ_API_KEY is missing."))
    state["report"] = {
        "incident_summary": "DB timeouts.",
        "observed_facts": [{"statement": "One DB timeout.", "evidence_ids": ["LOG-1"]},
                           "Unrelated claim about a deploy."],
        "possible_causes": [{"hypothesis": "Pool exhaustion", "confidence": "High",
                             "evidence_ids": ["LOG-1", "RB-1"],
                             "missing_evidence": ["Pool metrics"]}],
        "recommended_checks": ["Check the pool [RB-1]"],
        "root_cause_confirmed": True,
        "limitations": [],
        "model": "test-model",
        "usage": {"total_tokens": 5},
        "llm": {"status": "completed", "attempts": 1},
    }
    return graph.verify_node(state)["report"]


@pytest.mark.parametrize("fallback", [False, True])
def test_dashboard_renders_grounded_report(isolated_db, recent_incident_log, fallback):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    incident_id = incident_store.list_incidents()[0]["id"]

    app.session_state["investigation_reports"] = {
        incident_id: _grounded_report(fallback)
    }
    app.run()

    assert not app.exception
    headings = " ".join(m.value for m in app.markdown)
    assert "Observed Facts (grounded in evidence)" in headings
    assert "AI-Generated Hypotheses" in headings
    assert "Missing Evidence" in headings
    assert "Evidence Sources" in headings
    code = " ".join(c.value for c in app.code)
    if fallback:
        assert any("deterministic findings only" in e.value for e in app.error)
        assert "payment_service.md" in " ".join(m.value for m in app.markdown)
    else:
        assert "Check pool saturation." in code  # cited runbook excerpt
        assert "Rule-Based Candidate Causes (deterministic)" in headings
        assert any("Supported by current logs" in s.value for s in app.success)


ACTION = "recover_database_connectivity"


def _dashboard_with_engineer():
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    incident_id = incident_store.list_incidents()[0]["id"]
    app.sidebar.text_input[0].input("alice").run()
    return app, incident_id


def test_dashboard_shows_simulated_remediation_recommendation(
    isolated_db, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    assert not app.exception
    text = " ".join(m.value for m in app.markdown)
    assert "Remediation (simulated, approval required)" in text
    assert "Recover database connectivity (simulated)" in text
    assert "Expected outcome:" in text and "Risks:" in text
    assert any("Risk: Medium" in w.value for w in app.warning)


def test_dashboard_approval_requires_confirmation(isolated_db, recent_incident_log):
    from incident_copilot import remediation_engine

    app, incident_id = _dashboard_with_engineer()

    app.button(
        key=f"FormSubmitter:remediation_form_{incident_id}_{ACTION}-Approve"
    ).click().run()

    assert not app.exception
    assert any("Explicit confirmation" in e.value for e in app.error)
    assert remediation_engine.list_remediations(incident_id) == []


def test_dashboard_approve_execute_verify_flow(isolated_db, recent_incident_log):
    from incident_copilot import remediation_engine

    app, incident_id = _dashboard_with_engineer()

    app.checkbox(key=f"remediation_confirm_{incident_id}_{ACTION}").check()
    app.button(
        key=f"FormSubmitter:remediation_form_{incident_id}_{ACTION}-Approve"
    ).click().run()
    [record] = remediation_engine.list_remediations(incident_id)
    assert record["status"] == "approved"
    assert record["decided_by"] == "alice"

    app.button(key=f"remediation_execute_{record['id']}").click().run()
    record = remediation_engine.get_remediation(record["id"])
    assert record["status"] == "executed"
    assert record["execution_result"]["simulated"] is True

    app.button(key=f"remediation_verify_{record['id']}").click().run()

    assert not app.exception
    record = remediation_engine.get_remediation(record["id"])
    # The only log lines predate execution, so recovery is not yet proven.
    assert [v["status"] for v in record["verifications"]] == ["pending"]
    assert any("Pending" in i.value for i in app.info)
    events = [e["event_type"] for e in incident_store.list_incident_events(incident_id)]
    assert {"remediation_approved", "remediation_executed",
            "remediation_verification"} <= set(events)


# ---------------------------------------------------------------------------
# Incident panels keep their identity (an open panel must not close)
# ---------------------------------------------------------------------------
# Open/closed is browser state AppTest cannot see. Streamlit keeps it as long
# as the panel's key is unchanged, so these tests check the key given to each
# panel on every rerun.


@pytest.fixture
def incident_panels(monkeypatch):
    """Record ``(label, key)`` of incident panels; cleared by the test."""
    import streamlit

    # Load the embedding model before recent_incident_log writes its lines, so
    # a slow first load cannot push them out of the 60 s detection window.
    import incident_copilot.vector_store  # noqa: F401

    panels = []
    original = streamlit.expander

    def recording_expander(label, *args, **kwargs):
        if label.startswith("#"):
            panels.append((label, kwargs.get("key")))
        return original(label, *args, **kwargs)

    monkeypatch.setattr(streamlit, "expander", recording_expander)
    return panels


def _rerun(app, panels):
    panels.clear()
    app.run()
    assert not app.exception
    return list(panels)


def _write_log(log_file, messages):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    log_file.write_text(
        "\n".join(f"{now} {message}" for message in messages), encoding="utf-8"
    )


def test_incident_panel_key_survives_status_change(
    isolated_db, incident_panels, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    [(label, key)] = _rerun(app, incident_panels)
    incident_id = incident_store.list_incidents()[0]["id"]
    assert key == f"incident_panel_{incident_id}"
    assert "(Active)" in label

    incident_store.change_status(incident_id, "Acknowledged", "alice")

    [(new_label, new_key)] = _rerun(app, incident_panels)
    assert "(Acknowledged)" in new_label
    assert new_key == key


def test_incident_panel_key_survives_new_incident_above(
    isolated_db, incident_panels, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    [first] = _rerun(app, incident_panels)

    _write_log(recent_incident_log, [
        "ERROR payment-api upstream fraud-check dependency timed out status=504 "
        "reason=simulated_failure scenario=dependency_failure latency_ms=5"
    ] * 3)

    panels = _rerun(app, incident_panels)
    assert len(panels) == 2
    assert panels[1] == first  # same panel, now in second position
    assert panels[0][1] != first[1]  # keys are unique per incident


def test_incident_panel_key_survives_alert_disappearing(
    isolated_db, incident_panels, recent_incident_log
):
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    _rerun(app, incident_panels)
    assert any("Incident detected" in e.value for e in app.error)
    # Acknowledged incidents are not auto-recovered, so only the alert changes.
    incident_id = incident_store.list_incidents()[0]["id"]
    incident_store.change_status(incident_id, "Acknowledged", "alice")
    before = _rerun(app, incident_panels)

    _write_log(recent_incident_log, [
        "INFO payment-api request completed status=200 latency_ms=5"
    ])

    after = _rerun(app, incident_panels)
    assert not any("Incident detected" in e.value for e in app.error)
    assert [key for _, key in before] == [f"incident_panel_{incident_id}"]
    assert after == before
