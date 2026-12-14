import pytest

from incident_copilot import incident_store as store


def detection(
    service="payment-api",
    category="database_failure",
    evidence=None,
    severity="High",
    first_seen="2026-10-27T10:00:00+00:00",
    last_seen="2026-10-27T10:00:30+00:00",
):
    evidence = evidence or [
        "2026-10-27T10:00:00Z ERROR payment-api database timeout",
    ]
    return {
        "title": f"{category} in {service}",
        "severity": severity,
        "service": service,
        "error_count": len(evidence),
        "description": "test detection",
        "evidence": evidence,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "signals": [{"signal": "error_burst"}],
        "technical_classification": {"primary_category": category},
    }


def test_new_detection_creates_incident_with_timeline(isolated_db):
    saved = store.record_incident(detection())

    assert saved["status"] == "Active"
    assert saved["fingerprint"] == "payment-api|database_failure"
    assert saved["technical_category"] == "database_failure"
    assert saved["signals"] == [{"signal": "error_burst"}]
    assert saved["correlation_id"] == f"COR-{saved['id']}"
    events = store.list_incident_events(saved["id"])
    assert [event["event_type"] for event in events] == ["detected"]


def test_repeat_detection_is_deduplicated(isolated_db):
    first = store.record_incident(detection())
    second = store.record_incident(detection(
        evidence=[
            "2026-10-27T10:00:00Z ERROR payment-api database timeout",
            "2026-10-27T10:00:40Z ERROR payment-api database timeout",
        ],
        severity="Critical",
        last_seen="2026-10-27T10:00:40+00:00",
    ))

    assert second["id"] == first["id"]
    assert len(store.list_incidents()) == 1
    assert len(second["evidence"]) == 2
    assert second["occurrence_count"] == 2
    assert second["severity"] == "Critical"
    assert second["last_seen"] == "2026-10-27T10:00:40+00:00"


def test_rerun_with_same_evidence_does_not_inflate_counts(isolated_db):
    store.record_incident(detection())
    again = store.record_incident(detection(severity="Medium"))

    assert again["occurrence_count"] == 1
    assert again["severity"] == "High"  # never downgraded


def test_different_category_same_service_is_correlated(isolated_db):
    first = store.record_incident(detection())
    second = store.record_incident(detection(
        category="dependency_failure",
        first_seen="2026-10-27T10:02:00+00:00",
        last_seen="2026-10-27T10:02:20+00:00",
    ))

    assert second["id"] != first["id"]
    assert second["correlation_id"] == first["correlation_id"]
    assert len(store.list_correlated_incidents(first["correlation_id"])) == 2


def test_distant_incidents_are_not_correlated(isolated_db):
    first = store.record_incident(detection())
    other = store.record_incident(detection(
        category="dependency_failure",
        first_seen="2026-10-27T12:00:00+00:00",
        last_seen="2026-10-27T12:00:20+00:00",
    ))

    assert other["correlation_id"] != first["correlation_id"]


def test_human_lifecycle(isolated_db):
    incident = store.record_incident(detection())
    incident_id = incident["id"]

    acked = store.acknowledge_incident(incident_id, "alice", "On it")
    assert acked["status"] == "Acknowledged"
    assert acked["acknowledged_by"] == "alice"

    store.assign_incident(incident_id, "bob", actor="alice")
    store.add_incident_note(incident_id, "bob", "Checked pool metrics")
    store.change_status(incident_id, "Investigating", "bob")

    with pytest.raises(ValueError):
        store.resolve_incident(incident_id, "bob", resolution_summary=" ")

    resolved = store.resolve_incident(
        incident_id, "bob", "Simulated scenario ended."
    )
    assert resolved["status"] == "Resolved"
    assert resolved["resolved_by"] == "bob"
    assert resolved["assigned_to"] == "bob"

    types = [e["event_type"] for e in store.list_incident_events(incident_id)]
    assert types == [
        "detected", "status_changed", "assigned", "note",
        "status_changed", "status_changed",
    ]


def test_invalid_transitions_rejected(isolated_db):
    incident_id = store.record_incident(detection())["id"]

    with pytest.raises(store.InvalidTransitionError):
        store.change_status(incident_id, "Mitigated", "alice")
    with pytest.raises(store.InvalidTransitionError):
        store.change_status(incident_id, "Recovered", "alice")
    with pytest.raises(ValueError):
        store.change_status(incident_id, "Bogus", "alice")
    with pytest.raises(ValueError):
        store.acknowledge_incident(incident_id, "  ")
    with pytest.raises(store.IncidentNotFoundError):
        store.get_incident(9999)


def test_reopen_clears_resolution(isolated_db):
    incident_id = store.record_incident(detection())["id"]
    store.resolve_incident(incident_id, "alice", "done")

    reopened = store.change_status(incident_id, "Investigating", "alice")

    assert reopened["resolved_at"] is None
    assert reopened["acknowledged_at"] is not None
    assert store.list_incident_events(incident_id)[-1]["event_type"] == "reopened"


def test_resolved_incident_recurrence_creates_new_incident(isolated_db):
    first = store.record_incident(detection())
    store.resolve_incident(first["id"], "alice", "done")

    recurrence = store.record_incident(detection(
        first_seen="2026-10-27T10:03:00+00:00",
        last_seen="2026-10-27T10:03:30+00:00",
    ))

    assert recurrence["id"] != first["id"]
    assert recurrence["correlation_id"] == first["correlation_id"]


@pytest.mark.parametrize("close", ["resolve", "recover"])
def test_redetecting_closed_errors_does_not_reopen_a_duplicate(isolated_db, close):
    # The dashboard re-runs detection over its lookback window, so the
    # errors of an incident closed a moment ago are detected again.
    first = store.record_incident(detection())
    if close == "resolve":
        store.resolve_incident(first["id"], "alice", "done")
    else:
        store.recover_stale_incidents(recovery_after_seconds=1)
    events_before = store.list_incident_events(first["id"])

    again = store.record_incident(detection())

    assert again["id"] == first["id"]
    assert again["status"] in store.CLOSED_STATUSES
    assert len(store.list_incidents()) == 1
    assert store.list_incident_events(first["id"]) == events_before


def test_errors_after_closure_still_open_a_recurrence(isolated_db):
    first = store.record_incident(detection())
    store.resolve_incident(first["id"], "alice", "done")

    recurrence = store.record_incident(detection(
        evidence=["2026-10-27T10:00:31Z ERROR payment-api database timeout"],
        last_seen="2026-10-27T10:00:31+00:00",
    ))

    assert recurrence["id"] != first["id"]
    assert recurrence["status"] == "Active"


def test_auto_recovery_skips_acknowledged_incidents(isolated_db):
    stale = store.record_incident(detection())
    owned = store.record_incident(detection(category="timeout"))
    store.acknowledge_incident(owned["id"], "alice")

    assert store.recover_stale_incidents(recovery_after_seconds=1) == 1
    assert store.get_incident(stale["id"])["status"] == "Recovered"
    assert store.get_incident(owned["id"])["status"] == "Acknowledged"


def test_legacy_detection_without_classification(isolated_db):
    legacy = detection()
    del legacy["technical_classification"]
    del legacy["signals"]

    saved = store.record_incident(legacy)

    assert saved["fingerprint"] == "payment-api|unknown"
    assert saved["signals"] == []


def test_list_incidents_filters_by_status(isolated_db):
    first = store.record_incident(detection())
    store.record_incident(detection(category="timeout"))
    store.acknowledge_incident(first["id"], "alice")

    assert [i["id"] for i in store.list_incidents(status="Acknowledged")] == [
        first["id"]
    ]
    with pytest.raises(ValueError):
        store.list_incidents(status="nope")
