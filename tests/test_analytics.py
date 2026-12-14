"""Analytics calculations on hand-built records with hand-computed answers."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from incident_copilot import analytics as an
from incident_copilot import db
from incident_copilot import incident_store as store

BASE = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)


def ts(minutes: float = 0, days: int = 0, base: datetime = BASE) -> str:
    return (base + timedelta(days=days, minutes=minutes)).isoformat()


def add(service="payment-api", category="database_failure", severity="High",
        status="Active", first_seen=None, created=None, acknowledged=None,
        resolved=None, recovered=None, occurrences=1, correlation=None,
        fingerprint=None) -> int:
    """Insert one incident row directly (full control over timestamps)."""
    created = created or ts()
    with db.transaction() as connection:
        cursor = connection.execute(
            """
            INSERT INTO incidents (service, title, severity, status, error_count,
                first_seen, last_seen, evidence_json, created_at, updated_at,
                recovered_at, fingerprint, technical_category, occurrence_count,
                correlation_id, acknowledged_at, resolved_at)
            VALUES (?, 't', ?, ?, 3, ?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (service, severity, status, first_seen or created, created, created,
             created, recovered, fingerprint or f"{service}|{category}", category,
             occurrences, correlation, acknowledged, resolved),
        )
        incident_id = cursor.lastrowid
        if correlation is None:
            connection.execute("UPDATE incidents SET correlation_id = ? WHERE id = ?",
                               (f"COR-{incident_id}", incident_id))
    return incident_id


def compute(**filters):
    return an.compute_analytics(an.AnalyticsFilters(**filters))


# ------------------------------------------------------------- empty data


def test_empty_database_gives_zero_counts_and_na_metrics(isolated_db):
    result = compute()

    assert result["summary"]["total"] == 0
    assert result["trend"]["periods"] == []
    assert result["trend"]["closed_not_plotted"] == 0
    assert result["distribution"]["by_category"] == {}
    assert result["top_services"] == []
    for stats in result["time_metrics"].values():
        assert stats["mean_seconds"] is None and stats["count"] == 0
    remediation = result["remediation"]
    assert remediation["records"] == 0
    for key in ("approval_rate", "execution_rate", "execution_success_rate",
                "verification_success_rate", "mean_seconds_approval_to_execution"):
        assert remediation[key] is None
    assert an.filter_options()["first_date"] is None


def test_missing_remediation_tables_are_reported(isolated_db):
    with db.transaction() as connection:
        connection.execute("DROP TABLE remediation_verifications")
        connection.execute("DROP TABLE remediation_actions")
    add()

    result = compute()

    assert result["remediation"]["available"] is False
    assert result["summary"]["total"] == 1


# ------------------------------------------------------------------ summary


def test_status_groups(isolated_db):
    for status in ("Active", "Acknowledged", "Investigating", "Mitigated",
                   "Resolved", "Resolved", "Recovered"):
        add(status=status)

    summary = compute()["summary"]

    assert summary["total"] == 7
    assert summary["active"] == 3
    assert summary["mitigated"] == 1
    assert summary["resolved"] == 2
    assert summary["closed"] == 3
    assert sum(summary["by_status"].values()) == 7


# ------------------------------------------------------------ time metrics


def test_mttd_mtta_mttr_and_auto_recovery(isolated_db):
    # MTTD 30s and 90s -> mean 60s, median 60s.
    add(first_seen=ts(0), created=ts(0.5), acknowledged=ts(5.5),
        resolved=ts(60.5), status="Resolved")
    add(first_seen=ts(0), created=ts(1.5), acknowledged=ts(11.5),
        resolved=ts(181.5), status="Resolved")
    add(first_seen=ts(0), created=ts(0), recovered=ts(10), status="Recovered")

    times = compute()["time_metrics"]

    assert times["mttd"]["mean_seconds"] == pytest.approx(40.0)   # (30+90+0)/3
    assert times["mttd"]["median_seconds"] == pytest.approx(30.0)
    assert times["mtta"]["mean_seconds"] == pytest.approx(450.0)   # 5 min and 10 min
    assert times["mttr"]["mean_seconds"] == pytest.approx(7200.0)  # 1 h and 3 h
    assert times["mttr"]["count"] == 2
    assert times["mean_time_to_auto_recovery"]["mean_seconds"] == pytest.approx(600.0)


def test_mttr_ignores_resolved_timestamp_on_reopened_or_open_incidents(isolated_db):
    add(status="Investigating", resolved=ts(30))  # stale value must not count

    assert compute()["time_metrics"]["mttr"]["mean_seconds"] is None


def test_unparseable_and_negative_durations_are_excluded_and_counted(isolated_db):
    add(first_seen="t1", created=ts(1))            # legacy placeholder
    add(first_seen=ts(10), created=ts(0))          # created before first error
    add(first_seen=ts(0), created=ts(2))           # 120 s, the only valid one

    mttd = compute()["time_metrics"]["mttd"]

    assert mttd["count"] == 1
    assert mttd["mean_seconds"] == pytest.approx(120.0)
    assert mttd["excluded_missing_or_unparseable"] == 1
    assert mttd["excluded_negative"] == 1


def test_time_zone_offsets_are_normalised(isolated_db):
    add(first_seen="2026-11-02T14:30:00+05:30", created="2026-11-02T09:01:00+00:00")

    assert compute()["time_metrics"]["mttd"]["mean_seconds"] == pytest.approx(60.0)


# ---------------------------------------------------------------- filters


def test_filters_by_date_category_severity_service_and_status(isolated_db):
    add(category="database_failure", severity="High", created=ts(days=0))
    add(category="database_failure", severity="Critical", created=ts(days=1),
        status="Resolved", resolved=ts(60, days=1))
    add(category="rate_limiting", severity="Medium", created=ts(days=2),
        service="ledger-api")

    assert compute(start_date=date(2026, 11, 3))["summary"]["total"] == 2
    assert compute(end_date=date(2026, 11, 3))["summary"]["total"] == 2  # inclusive
    assert compute(start_date=date(2026, 11, 3),
                   end_date=date(2026, 11, 3))["summary"]["total"] == 1
    assert compute(categories=("rate_limiting",))["summary"]["total"] == 1
    assert compute(severities=("High", "Critical"))["summary"]["total"] == 2
    assert compute(services=("ledger-api",))["top_services"][0]["service"] == "ledger-api"
    resolved = compute(statuses=("Resolved",))
    assert resolved["summary"]["total"] == 1
    assert resolved["time_metrics"]["mttr"]["count"] == 1
    assert compute(categories=("network_failure",))["summary"]["total"] == 0


def test_filters_reject_invalid_input():
    with pytest.raises(ValueError, match="start_date"):
        an.AnalyticsFilters(start_date=date(2026, 2, 2), end_date=date(2026, 2, 1))
    with pytest.raises(ValueError, match="Unknown status"):
        an.AnalyticsFilters(statuses=("Exploded",))


def test_filter_values_are_parameterised_not_interpolated(isolated_db):
    add()
    hostile = "x') OR 1=1 --"

    assert compute(services=(hostile,))["summary"]["total"] == 0


def test_filter_options_reflect_stored_values(isolated_db):
    add(severity="Low", created=ts(days=0))
    add(severity="Critical", category="network_failure", created=ts(days=4),
        status="Resolved", resolved=ts(days=4, minutes=1))

    options = an.filter_options()

    assert options["severities"] == ["Low", "Critical"]  # severity order, not alphabetical
    assert options["categories"] == ["database_failure", "network_failure"]
    assert options["statuses"] == ["Active", "Resolved"]
    assert (options["first_date"], options["last_date"]) == (date(2026, 11, 2),
                                                             date(2026, 11, 6))


# ------------------------------------------------------------------- trend


def test_daily_trend_is_zero_filled_with_severity_and_closed_series(isolated_db):
    add(severity="High", created=ts(days=0), status="Recovered", recovered=ts(days=2))
    add(severity="Low", created=ts(days=0))
    add(severity="Critical", created=ts(days=3))

    trend = compute()["trend"]

    assert trend["granularity"] == "day"
    days = {p["period"]: p for p in trend["periods"]}
    assert list(days) == ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    assert days["2026-11-02"]["detected"] == 2
    assert days["2026-11-02"]["High"] == 1 and days["2026-11-02"]["Low"] == 1
    assert days["2026-11-03"]["detected"] == 0
    assert days["2026-11-04"]["closed"] == 1
    assert days["2026-11-05"]["Critical"] == 1


def test_trend_respects_date_filter_bounds(isolated_db):
    add(created=ts(days=1))

    periods = an.compute_analytics(
        an.AnalyticsFilters(start_date=date(2026, 11, 1), end_date=date(2026, 11, 5))
    )["trend"]["periods"]

    assert [p["period"] for p in periods][0] == "2026-11-01"
    assert len(periods) == 5
    assert sum(p["detected"] for p in periods) == 1


def test_weekly_trend_groups_by_monday(isolated_db):
    # 2026-11-02 is a Monday.
    add(created=ts(days=0))
    add(created=ts(days=6))   # Sunday, same week
    add(created=ts(days=7))   # next Monday

    trend = an.compute_analytics(granularity="week")["trend"]

    assert trend["granularity"] == "week"
    assert [(p["period"], p["detected"]) for p in trend["periods"]] == [
        ("2026-11-02", 2), ("2026-11-09", 1),
    ]


def test_auto_granularity_switches_to_weeks_for_long_ranges(isolated_db):
    add(created=ts(days=0))
    add(created=ts(days=120))

    assert compute()["trend"]["granularity"] == "week"


def test_trend_includes_closures_after_the_latest_detection(isolated_db):
    # Both detected on 2 November; closed 3 and 5 days later.
    add(status="Resolved", created=ts(0), resolved=ts(days=3))
    add(status="Recovered", created=ts(0), recovered=ts(days=5))

    # No filter, and the Analytics page's default (first to last detection date).
    detected_on = date(2026, 11, 2)
    for filters in ({}, {"start_date": detected_on, "end_date": detected_on}):
        result = compute(**filters)
        days = {p["period"]: p for p in result["trend"]["periods"]}

        assert list(days) == [f"2026-11-0{d}" for d in range(2, 8)]
        assert [p["detected"] for p in days.values()] == [2, 0, 0, 0, 0, 0]
        assert [p["closed"] for p in days.values()] == [0, 0, 0, 1, 0, 1]
        assert result["trend"]["closed_not_plotted"] == 0
        # The summary and durations do not depend on the trend range.
        assert result["summary"]["total"] == 2 and result["summary"]["closed"] == 2
        assert result["time_metrics"]["mttr"]["mean_seconds"] == pytest.approx(3 * 86400)


def test_trend_end_date_still_excludes_later_detections(isolated_db):
    add(status="Resolved", created=ts(0), resolved=ts(days=4))
    add(created=ts(days=2))                                        # outside the filter
    add(status="Resolved", created=ts(days=2), resolved=ts(days=3))  # outside the filter

    periods = compute(end_date=date(2026, 11, 2))["trend"]["periods"]

    assert periods[-1]["period"] == "2026-11-06"
    assert sum(p["detected"] for p in periods) == 1
    assert sum(p["closed"] for p in periods) == 1


def test_weekly_trend_includes_later_closing_week(isolated_db):
    add(status="Resolved", created=ts(0), resolved=ts(days=16))  # Wednesday, week 3

    trend = an.compute_analytics(granularity="week")["trend"]

    assert [(p["period"], p["detected"], p["closed"]) for p in trend["periods"]] == [
        ("2026-11-02", 1, 0), ("2026-11-09", 0, 0), ("2026-11-16", 0, 1),
    ]


def test_reopened_incident_does_not_extend_the_trend(isolated_db):
    add(status="Investigating", created=ts(0), resolved=ts(days=9))  # stale value

    trend = compute()["trend"]

    assert [p["period"] for p in trend["periods"]] == ["2026-11-02"]
    assert trend["periods"][0]["closed"] == 0


def test_trend_counts_closures_it_cannot_plot(isolated_db):
    add(status="Resolved", resolved=None)
    add(status="Recovered", recovered="t1")                  # unparseable
    add(status="Resolved", resolved=ts(days=-5))             # before any detection
    add(status="Resolved", resolved=ts(days=1))

    result = compute()

    assert [(p["period"], p["closed"]) for p in result["trend"]["periods"]] == [
        ("2026-11-02", 0), ("2026-11-03", 1),
    ]
    assert result["trend"]["closed_not_plotted"] == 3
    assert result["summary"]["closed"] == 4


def test_trend_with_missing_detection_dates(isolated_db):
    add(status="Resolved", created="t1", resolved=ts(days=1))

    trend = compute()["trend"]

    # The closure is still plotted; the undated detection is not guessed.
    assert [(p["period"], p["detected"], p["closed"]) for p in trend["periods"]] == [
        ("2026-11-03", 0, 1),
    ]


def test_trend_without_any_usable_dates(isolated_db):
    add(status="Resolved", created="t1", resolved=None)

    trend = compute()["trend"]

    assert trend["periods"] == [] and trend["closed_not_plotted"] == 1


def test_invalid_granularity(isolated_db):
    add()
    with pytest.raises(ValueError):
        an.compute_analytics(granularity="hour")


# ------------------------------------------------- distribution & services


def test_distribution_and_crosstab(isolated_db):
    add(category="database_failure", severity="High")
    add(category="database_failure", severity="Critical")
    add(category="rate_limiting", severity="Medium")

    distribution = compute()["distribution"]

    assert distribution["by_category"] == {"database_failure": 2, "rate_limiting": 1}
    assert list(distribution["by_severity"]) == ["Medium", "High", "Critical"]
    assert distribution["category_by_severity"][0] == {
        "category": "database_failure", "Medium": 0, "High": 1, "Critical": 1,
    }


def test_top_services_ranked_and_limited(isolated_db):
    for _ in range(3):
        add(service="payment-api", occurrences=2)
    add(service="ledger-api", status="Recovered", recovered=ts(5))

    with db.transaction() as connection:
        rows = an.top_services(connection, an.AnalyticsFilters(), limit=1)
    full = compute()["top_services"]

    assert rows == [{"service": "payment-api", "incidents": 3, "detection_cycles": 6,
                     "closed": 0, "categories": 1}]
    assert full[1]["service"] == "ledger-api" and full[1]["closed"] == 1


# ------------------------------------------------ recurrence & correlation


def test_recurrence_and_correlation_patterns(isolated_db):
    first = add(category="database_failure", status="Resolved", resolved=ts(30),
                correlation="COR-A", occurrences=3)
    add(category="database_failure", created=ts(days=1), correlation="COR-B")
    add(category="dependency_timeout", correlation="COR-A")
    add(category="resource_exhaustion", correlation="COR-A")
    store.change_status(first, "Investigating", "alice", note="came back")

    recurrence = compute()["recurrence"]

    assert recurrence["repeat_detections"] == 2
    assert recurrence["incidents_with_repeat_detections"] == 1
    [fingerprint] = recurrence["recurring_fingerprints"]
    assert fingerprint["fingerprint"] == "payment-api|database_failure"
    assert fingerprint["incidents"] == 2
    assert recurrence["reopened_incidents"] == 1
    [group] = recurrence["correlation_groups"]
    assert group["correlation_id"] == "COR-A" and group["incidents"] == 3
    assert recurrence["incidents_in_correlated_groups"] == 3
    pairs = {(p["category_a"], p["category_b"]) for p in recurrence["category_pairs"]}
    assert ("database_failure", "dependency_timeout") in pairs
    assert len(pairs) == 3


# -------------------------------------------------------------- remediation


def _incident_with_db_evidence() -> dict:
    lines = [f"2026-11-02T09:00:0{i}Z ERROR payment-api database connection timeout "
             "status=500" for i in (1, 2, 3)]
    return store.record_incident({
        "title": "db", "severity": "High", "service": "payment-api", "error_count": 3,
        "description": "d", "evidence": lines,
        "first_seen": "2026-11-02T09:00:01+00:00", "last_seen": "2026-11-02T09:00:03+00:00",
        "signals": [], "technical_classification": {"category": "database_failure"},
    })


def test_remediation_rates_from_real_records(isolated_db):
    from incident_copilot import remediation_engine as engine
    from incident_copilot.config import RemediationSettings
    from incident_copilot.simulated_environment import SimulatedEnvironment

    settings = RemediationSettings(action_cooldown_seconds=0,
                                   max_executions_per_incident=5)
    incident = _incident_with_db_evidence()
    action = "recover_database_connectivity"
    t0 = datetime.now(timezone.utc)

    # 1: approved -> executed -> verified (2 attempts: pending, recovered)
    r1 = engine.approve_remediation(incident["id"], action, "alice", True,
                                    justification="retry after failure", now=t0)
    engine.execute_remediation(r1["id"], "alice", settings=settings,
                               now=t0 + timedelta(seconds=30))
    ok = "\n".join(
        (t0 + timedelta(seconds=40 + 10 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        + " INFO payment-api request completed status=200" for i in range(6))
    engine.verify_remediation(r1["id"], "bob", log_text=ok, settings=settings,
                              now=t0 + timedelta(seconds=40))
    engine.verify_remediation(r1["id"], "bob", log_text=ok, settings=settings,
                              now=t0 + timedelta(seconds=95))
    # 2: approved -> execution fails
    r2 = engine.approve_remediation(incident["id"], action, "alice", True,
                                    justification="retry after failure", now=t0)
    engine.execute_remediation(r2["id"], "alice", settings=settings, now=t0,
                               environment=SimulatedEnvironment({action}))
    # 3: approved -> executed -> not recovered
    r3 = engine.approve_remediation(incident["id"], action, "alice", True,
                                    justification="retry after failure", now=t0)
    engine.execute_remediation(r3["id"], "alice", settings=settings,
                               now=t0 + timedelta(seconds=90))
    bad = (t0 + timedelta(seconds=100)).strftime("%Y-%m-%dT%H:%M:%SZ") + \
        " ERROR payment-api database connection timeout status=500"
    engine.verify_remediation(r3["id"], "bob", log_text=bad, settings=settings,
                              now=t0 + timedelta(seconds=110))
    # 4: rejected; 5: approved then cancelled
    engine.reject_remediation(incident["id"], action, "carol", "not now")
    r5 = engine.approve_remediation(incident["id"], action, "alice", True,
                                    justification="retry after failure", now=t0)
    engine.cancel_remediation(r5["id"], "alice")

    remediation = compute()["remediation"]

    assert (remediation["records"], remediation["approved"], remediation["rejected"]) == (5, 4, 1)
    assert remediation["approval_rate"] == pytest.approx(4 / 5)
    assert remediation["executed"] == 3
    assert remediation["execution_rate"] == pytest.approx(3 / 4)
    assert remediation["execution_success_rate"] == pytest.approx(2 / 3)
    assert remediation["verification_success_rate"] == pytest.approx(1 / 2)
    assert remediation["cancelled"] == 1
    assert remediation["verification_attempts"] == {"pending": 1, "recovered": 1,
                                                    "not_recovered": 1}
    # approval -> execution: 30 s, 0 s, 90 s
    assert remediation["mean_seconds_approval_to_execution"] == pytest.approx(40.0)
    assert remediation["by_action"][0]["records"] == 5

    # Remediation metrics follow the incident filter.
    assert compute(categories=("rate_limiting",))["remediation"]["records"] == 0


def test_pending_verifications_do_not_count_as_failures(isolated_db):
    from incident_copilot import remediation_engine as engine
    from incident_copilot.config import RemediationSettings

    settings = RemediationSettings(action_cooldown_seconds=0)
    incident = _incident_with_db_evidence()
    t0 = datetime.now(timezone.utc)
    record = engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                        "alice", True, now=t0)
    engine.execute_remediation(record["id"], "alice", settings=settings, now=t0)
    engine.verify_remediation(record["id"], "bob", log_text="", settings=settings,
                              now=t0 + timedelta(seconds=10))

    remediation = compute()["remediation"]

    assert remediation["awaiting_verification"] == 1
    assert remediation["verification_success_rate"] is None  # no decided verification


# ------------------------------------------------------- quality & helpers


def test_data_quality_counts(isolated_db):
    add(first_seen="t1")
    add(status="Resolved", resolved=None, category="unknown")

    quality = compute()["data_quality"]

    assert quality["unparseable_first_seen"] == 1
    assert quality["resolved_without_timestamp"] == 1
    assert quality["unknown_category"] == 1
    assert quality["incidents_in_database"] == 2


def test_incidents_recorded_by_the_store_are_analysed(isolated_db):
    _incident_with_db_evidence()

    result = compute()

    assert result["summary"]["active"] == 1
    assert result["distribution"]["by_category"] == {"database_failure": 1}
    assert result["time_metrics"]["mttd"]["count"] == 1


@pytest.mark.parametrize(
    "seconds,text",
    [(None, "N/A"), (0, "0s"), (59.4, "59s"), (61, "1m 1s"), (3720, "1h 2m"),
     (90000, "1d 1h")],
)
def test_format_duration(seconds, text):
    assert an.format_duration(seconds) == text


def test_format_rate():
    assert an.format_rate(None) == "N/A"
    assert an.format_rate(0.756) == "76%"


def test_analytics_never_reads_evidence(isolated_db):
    add()
    with db.transaction() as connection:
        connection.execute("UPDATE incidents SET evidence_json = ?", (json.dumps(["x"] * 5),))
    prefix, _ = an._filtered(an.AnalyticsFilters())
    assert "evidence_json" not in prefix
