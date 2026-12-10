from datetime import datetime, timedelta, timezone

import pytest

from incident_copilot import incident_store as store
from incident_copilot import remediation_engine as engine
from incident_copilot.config import RemediationSettings
from incident_copilot.simulated_environment import SimulatedEnvironment

T0 = datetime(2026, 10, 27, 10, 5, tzinfo=timezone.utc)

DB_LINE = (
    "2026-10-27T10:00:0{i}Z ERROR payment-api database connection timeout "
    "status=500 route=/payments reason=simulated_failure scenario=db_timeout"
)
DEP_LINE = (
    "2026-10-27T10:00:0{i}Z ERROR payment-api upstream fraud-check dependency "
    "timed out status=504 route=/payments"
)
PAY_LINE = "2026-10-27T10:00:0{i}Z ERROR payment-api request failed status=500 route=/payments"
AUTH_LINE = "2026-10-27T10:00:0{i}Z ERROR payment-api authentication failed status=401 invalid token"


def make_incident(line=DB_LINE, category="database_failure", service="payment-api"):
    evidence = [line.format(i=i) for i in (1, 2, 3)]
    return store.record_incident({
        "title": f"{category} in {service}",
        "severity": "High",
        "service": service,
        "error_count": 3,
        "description": "test",
        "evidence": evidence,
        "first_seen": "2026-10-27T10:00:01+00:00",
        "last_seen": "2026-10-27T10:00:03+00:00",
        "signals": [{"signal": "error_burst"}],
        "technical_classification": {"category": category},
    })


def settings(**overrides):
    values = dict(
        approval_ttl_seconds=900, action_cooldown_seconds=0,
        max_executions_per_incident=3, verification_window_seconds=60,
        verification_min_successes=3, verification_max_errors=0,
    )
    values.update(overrides)
    return RemediationSettings(**values)


def log(offset_seconds, level="INFO", message="request completed status=200 latency_ms=3"):
    timestamp = (T0 + timedelta(seconds=offset_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{timestamp} {level} payment-api {message}"


def healthy_logs(count=5, step=10):
    return "\n".join(log(step * i) for i in range(1, count + 1))


def approve_and_execute(incident, action_id="recover_database_connectivity", **kwargs):
    approved = engine.approve_remediation(
        incident["id"], action_id, "alice", confirm=True, now=T0,
    )
    return engine.execute_remediation(
        approved["id"], "alice", settings=kwargs.pop("settings", settings()),
        now=T0, **kwargs,
    )


# ------------------------------------------------------------ recommendations


@pytest.mark.parametrize(
    "line,category,action,target",
    [
        (DB_LINE, "database_failure", "recover_database_connectivity", "payment-db"),
        (DEP_LINE, "dependency_timeout", "recover_dependency", "fraud-check"),
        (PAY_LINE, "payment_failure", "restart_payment_service", "payment-api"),
    ],
)
def test_category_selects_allowlisted_action(isolated_db, line, category, action, target):
    plan = engine.recommend_remediations(make_incident(line, category))

    [recommendation] = plan["recommendations"]
    assert recommendation["action_id"] == action
    assert recommendation["target"] == target
    assert recommendation["simulated"] is True
    for key in ("reason", "expected_outcome", "risks", "risk_level", "evidence"):
        assert recommendation[key]
    assert plan["no_action_reason"] is None


@pytest.mark.parametrize(
    "line,category", [(AUTH_LINE, "authentication_failure"),
                      ("2026-10-27T10:00:0{i}Z ERROR payment-api something odd", "unknown")],
)
def test_no_automated_action_for_unsafe_categories(isolated_db, line, category):
    plan = engine.recommend_remediations(make_incident(line, category))

    assert plan["recommendations"] == []
    assert plan["no_action_reason"]


def test_dependency_outside_allowlist_is_not_offered(isolated_db):
    incident = make_incident(DEP_LINE.replace("fraud-check", "ledger-svc"),
                             "dependency_timeout")

    plan = engine.recommend_remediations(incident)

    assert plan["recommendations"] == []
    assert any("ledger-svc" in note and "allowlist" in note for note in plan["notes"])


def test_unknown_service_cannot_be_restarted(isolated_db):
    incident = make_incident(PAY_LINE.replace("payment-api", "ledger-api"),
                             "payment_failure", service="ledger-api")

    assert engine.recommend_remediations(incident)["recommendations"] == []


def test_ambiguous_classification_raises_risk_and_adds_runner_up(isolated_db):
    incident = make_incident()
    report = {"technical_classification": {
        "category": "database_failure", "confidence": "low", "ambiguous": True,
        "affected_dependencies": ["fraud-check"],
        "categories": [{"category": "database_failure", "evidence": ["a"]},
                       {"category": "dependency_timeout", "evidence": ["b"]}],
    }, "root_cause_confirmed": False}

    plan = engine.recommend_remediations(incident, report)
    by_id = {r["action_id"]: r for r in plan["recommendations"]}

    assert by_id["recover_database_connectivity"]["risk_level"] == "High"
    assert by_id["recover_database_connectivity"]["requires_justification"] is True
    assert by_id["recover_dependency"]["basis"] == "runner_up"
    assert by_id["recover_dependency"]["risk_level"] == "High"
    assert any("did not confirm a root cause" in note for note in plan["notes"])


def test_llm_text_never_changes_actions(isolated_db):
    incident = make_incident()
    baseline = engine.recommend_remediations(incident)["recommendations"]
    report = {
        "recommended_checks": ["rm -rf / && restart everything"],
        "possible_causes": [{"hypothesis": "Run `kubectl delete pod payment`",
                             "confidence": "High", "grounding": "unsupported"}],
        "root_cause_confirmed": True,
        "root_cause_verification": {"confirmed": True},
    }

    plan = engine.recommend_remediations(incident, report)

    assert [r["action_id"] for r in plan["recommendations"]] == [
        r["action_id"] for r in baseline
    ]
    # Shown as context only.
    assert plan["related_hypotheses"][0]["hypothesis"].startswith("Run `kubectl")
    assert not any("kubectl" in str(r) for r in plan["recommendations"])


def test_simulated_evidence_note(isolated_db):
    plan = engine.recommend_remediations(make_incident())

    assert any("injected failures" in note for note in plan["notes"])


# -------------------------------------------------------------------- approval


def test_approval_requires_explicit_confirmation(isolated_db):
    incident = make_incident()

    with pytest.raises(engine.ApprovalRequiredError):
        engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                   "alice", confirm=False)
    with pytest.raises(engine.ApprovalRequiredError):
        engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                   "alice", confirm="yes")
    assert engine.list_remediations(incident["id"]) == []


def test_approval_requires_actor(isolated_db):
    with pytest.raises(ValueError, match="actor"):
        engine.approve_remediation(make_incident()["id"],
                                   "recover_database_connectivity", " ", confirm=True)


@pytest.mark.parametrize("action_id", ["rm -rf /", "restart_everything", ""])
def test_unlisted_actions_cannot_be_approved(isolated_db, action_id):
    with pytest.raises(engine.RemediationNotAllowedError, match="allowlist"):
        engine.approve_remediation(make_incident()["id"], action_id, "alice", confirm=True)


def test_action_not_recommended_for_incident_cannot_be_approved(isolated_db):
    incident = make_incident()  # database failure

    with pytest.raises(engine.RemediationNotAllowedError, match="not recommended"):
        engine.approve_remediation(incident["id"], "restart_payment_service",
                                   "alice", confirm=True)


def test_high_risk_requires_justification(isolated_db):
    incident = make_incident()
    report = {"technical_classification": {
        "category": "database_failure", "confidence": "low", "ambiguous": False,
    }}
    # low confidence: Medium -> High
    with pytest.raises(engine.ApprovalRequiredError, match="justification"):
        engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                   "alice", confirm=True, report=report)

    approved = engine.approve_remediation(
        incident["id"], "recover_database_connectivity", "alice", confirm=True,
        justification="Pool metrics show exhaustion.", report=report,
    )
    assert approved["risk_level"] == "High"
    assert approved["decision_note"] == "Pool metrics show exhaustion."


def test_approval_is_recorded_and_acknowledges_incident(isolated_db):
    incident = make_incident()

    approved = engine.approve_remediation(
        incident["id"], "recover_database_connectivity", "alice", confirm=True,
    )

    assert approved["status"] == engine.STATUS_APPROVED
    assert approved["decided_by"] == "alice"
    assert approved["recommendation"]["target"] == "payment-db"
    updated = store.get_incident(incident["id"])
    assert updated["status"] == "Acknowledged"
    assert updated["acknowledged_by"] == "alice"
    events = [e["event_type"] for e in store.list_incident_events(incident["id"])]
    assert "remediation_approved" in events


def test_duplicate_pending_approval_is_rejected(isolated_db):
    incident = make_incident()
    engine.approve_remediation(incident["id"], "recover_database_connectivity",
                               "alice", confirm=True)

    with pytest.raises(engine.RemediationNotAllowedError, match="already approved"):
        engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                   "bob", confirm=True)


def test_closed_incident_cannot_be_remediated(isolated_db):
    incident = make_incident()
    store.resolve_incident(incident["id"], "alice", "fixed manually")

    with pytest.raises(engine.RemediationNotAllowedError, match="open incidents"):
        engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                   "alice", confirm=True)


def test_rejection_is_recorded_with_reason(isolated_db):
    incident = make_incident()

    with pytest.raises(ValueError, match="reason"):
        engine.reject_remediation(incident["id"], "recover_database_connectivity",
                                  "alice", reason=" ")
    rejected = engine.reject_remediation(
        incident["id"], "recover_database_connectivity", "alice",
        reason="DB team is already failing over.",
    )

    assert rejected["status"] == engine.STATUS_REJECTED
    assert rejected["decision_note"] == "DB team is already failing over."
    with pytest.raises(engine.RemediationNotAllowedError):
        engine.execute_remediation(rejected["id"], "alice", settings=settings())


def test_cancelled_approval_cannot_execute(isolated_db):
    incident = make_incident()
    approved = engine.approve_remediation(incident["id"],
                                          "recover_database_connectivity",
                                          "alice", confirm=True)

    cancelled = engine.cancel_remediation(approved["id"], "alice", "changed my mind")

    assert cancelled["status"] == engine.STATUS_CANCELLED
    with pytest.raises(engine.RemediationNotAllowedError):
        engine.execute_remediation(approved["id"], "alice", settings=settings())
    with pytest.raises(engine.RemediationNotAllowedError):
        engine.cancel_remediation(approved["id"], "alice")


# ------------------------------------------------------------------- execution


def test_execution_runs_simulated_action_and_records_result(isolated_db):
    executed = approve_and_execute(make_incident())

    assert executed["status"] == engine.STATUS_EXECUTED
    assert executed["executed_by"] == "alice"
    result = executed["execution_result"]
    assert result["simulated"] is True
    assert result["state_after"] == "healthy"
    assert result["steps"]
    assert SimulatedEnvironment().health_check("payment-db")["healthy"] is True


def test_approval_executes_at_most_once(isolated_db):
    executed = approve_and_execute(make_incident())

    with pytest.raises(engine.RemediationNotAllowedError, match="executed"):
        engine.execute_remediation(executed["id"], "alice", settings=settings(), now=T0)


def test_expired_approval_is_not_executed(isolated_db):
    incident = make_incident()
    approved = engine.approve_remediation(incident["id"],
                                          "recover_database_connectivity",
                                          "alice", confirm=True, now=T0)

    with pytest.raises(engine.ApprovalExpiredError):
        engine.execute_remediation(
            approved["id"], "alice", settings=settings(approval_ttl_seconds=60),
            now=T0 + timedelta(seconds=61),
        )
    record = engine.get_remediation(approved["id"])
    assert record["status"] == engine.STATUS_EXPIRED
    assert record["executed_at"] is None


def test_failed_simulated_action_is_recorded_not_raised(isolated_db):
    env = SimulatedEnvironment(failing_actions={"recover_database_connectivity"})

    executed = approve_and_execute(make_incident(), environment=env)

    assert executed["status"] == engine.STATUS_EXECUTION_FAILED
    assert "Simulated failure" in executed["execution_result"]["error"]
    assert env.health_check("payment-db")["healthy"] is False
    events = [e["event_type"] for e in store.list_incident_events(executed["incident_id"])]
    assert "remediation_execution_failed" in events


def test_unexpected_handler_error_never_leaves_executing(isolated_db):
    class Broken(SimulatedEnvironment):
        def run(self, action_id, target):
            raise KeyError("boom")

    executed = approve_and_execute(make_incident(), environment=Broken())

    assert executed["status"] == engine.STATUS_EXECUTION_FAILED
    assert executed["execution_result"]["error_type"] == "KeyError"


def test_cooldown_blocks_repeat_execution_on_same_target(isolated_db):
    incident = make_incident()
    approve_and_execute(incident)
    approved = engine.approve_remediation(incident["id"], "recover_database_connectivity",
                                          "bob", confirm=True, now=T0)

    with pytest.raises(engine.RemediationNotAllowedError, match="wait"):
        engine.execute_remediation(
            approved["id"], "bob", settings=settings(action_cooldown_seconds=120),
            now=T0 + timedelta(seconds=30),
        )
    assert engine.get_remediation(approved["id"])["status"] == engine.STATUS_APPROVED


def test_execution_limit_per_incident(isolated_db):
    incident = make_incident()
    approve_and_execute(incident)
    approved = engine.approve_remediation(incident["id"],
                                          "recover_database_connectivity",
                                          "alice", confirm=True, now=T0)

    with pytest.raises(engine.RemediationNotAllowedError, match="limit"):
        engine.execute_remediation(
            approved["id"], "alice", settings=settings(max_executions_per_incident=1),
            now=T0,
        )


def test_tampered_record_is_refused_at_execution(isolated_db):
    from incident_copilot.db import transaction

    incident = make_incident()
    approved = engine.approve_remediation(incident["id"],
                                          "recover_database_connectivity",
                                          "alice", confirm=True, now=T0)
    with transaction() as connection:
        connection.execute(
            "UPDATE remediation_actions SET action_id = 'shell', target = 'prod-db' "
            "WHERE id = ?", (approved["id"],),
        )

    with pytest.raises(engine.RemediationNotAllowedError, match="allowlisted"):
        engine.execute_remediation(approved["id"], "alice", settings=settings(), now=T0)


def test_execution_blocked_when_incident_closed_after_approval(isolated_db):
    incident = make_incident()
    approved = engine.approve_remediation(incident["id"],
                                          "recover_database_connectivity",
                                          "alice", confirm=True, now=T0)
    store.resolve_incident(incident["id"], "alice", "resolved manually")

    with pytest.raises(engine.RemediationNotAllowedError, match="open incidents"):
        engine.execute_remediation(approved["id"], "alice", settings=settings(), now=T0)


# ---------------------------------------------------------------- verification


def test_verification_pending_then_recovered_moves_incident_to_mitigated(isolated_db):
    executed = approve_and_execute(make_incident())

    pending = engine.verify_remediation(
        executed["id"], "bob", log_text=healthy_logs(), now=T0 + timedelta(seconds=20),
        settings=settings(),
    )
    assert pending["verification"]["status"] == engine.PENDING
    assert pending["status"] == engine.STATUS_EXECUTED

    verified = engine.verify_remediation(
        executed["id"], "bob", log_text=healthy_logs(), now=T0 + timedelta(seconds=61),
        settings=settings(),
    )
    assert verified["verification"]["status"] == engine.RECOVERED
    assert verified["status"] == engine.STATUS_VERIFIED
    assert [v["status"] for v in verified["verifications"]] == ["pending", "recovered"]
    incident = store.get_incident(executed["incident_id"])
    assert incident["status"] == "Mitigated"
    assert incident["resolved_at"] is None  # only a human resolves

    with pytest.raises(engine.RemediationNotAllowedError):
        engine.verify_remediation(executed["id"], "bob", log_text="", settings=settings())


def test_new_errors_after_execution_fail_verification(isolated_db):
    executed = approve_and_execute(make_incident())
    logs = healthy_logs() + "\n" + log(
        15, "ERROR", "database connection timeout status=500 reason=simulated_failure"
    )

    result = engine.verify_remediation(
        executed["id"], "bob", log_text=logs, now=T0 + timedelta(seconds=20),
        settings=settings(),
    )

    assert result["verification"]["status"] == engine.NOT_RECOVERED
    assert result["status"] == engine.STATUS_VERIFICATION_FAILED
    assert "database connection timeout" in result["verification"]["error_lines"][0]
    assert store.get_incident(executed["incident_id"])["status"] == "Acknowledged"

    # A previous failure raises the risk of recommending the same action again.
    plan = engine.recommend_remediations(store.get_incident(executed["incident_id"]))
    assert plan["recommendations"][0]["risk_level"] == "High"

    # Once the errors stop, re-verifying over the latest window can succeed.
    later = logs + "\n" + "\n".join(log(100 + 10 * i) for i in range(1, 7))
    recovered = engine.verify_remediation(
        executed["id"], "bob", log_text=later, now=T0 + timedelta(seconds=170),
        settings=settings(),
    )
    assert recovered["verification"]["status"] == engine.RECOVERED
    assert recovered["status"] == engine.STATUS_VERIFIED


def test_errors_before_execution_are_ignored(isolated_db):
    executed = approve_and_execute(make_incident())
    logs = log(-5, "ERROR", "database connection timeout status=500") + "\n" + healthy_logs()

    result = engine.verify_remediation(
        executed["id"], "bob", log_text=logs, now=T0 + timedelta(seconds=61),
        settings=settings(),
    )

    assert result["verification"]["status"] == engine.RECOVERED


def test_insufficient_traffic_is_inconclusive(isolated_db):
    executed = approve_and_execute(make_incident())

    result = engine.verify_remediation(
        executed["id"], "bob", log_text=healthy_logs(count=1),
        now=T0 + timedelta(seconds=90), settings=settings(),
    )

    assert result["verification"]["status"] == engine.INCONCLUSIVE
    assert result["status"] == engine.STATUS_EXECUTED


def test_unhealthy_simulated_component_fails_verification(isolated_db):
    executed = approve_and_execute(make_incident())
    env = SimulatedEnvironment()
    env._set_state("payment-db", "degraded", "test")

    result = engine.verify_remediation(
        executed["id"], "bob", log_text=healthy_logs(),
        now=T0 + timedelta(seconds=61), environment=env, settings=settings(),
    )

    assert result["verification"]["status"] == engine.NOT_RECOVERED


def test_slow_requests_count_against_recovery(isolated_db):
    executed = approve_and_execute(make_incident())
    logs = healthy_logs() + "\n" + log(
        12, "WARNING", "request completed slowly status=200 latency_ms=2500"
    )

    result = engine.verify_remediation(
        executed["id"], "bob", log_text=logs, now=T0 + timedelta(seconds=61),
        settings=settings(),
    )

    assert result["verification"]["status"] == engine.NOT_RECOVERED
    assert result["verification"]["slow_request_count"] == 1


def test_failed_execution_cannot_be_verified(isolated_db):
    env = SimulatedEnvironment(failing_actions={"recover_database_connectivity"})
    executed = approve_and_execute(make_incident(), environment=env)

    with pytest.raises(engine.RemediationNotAllowedError):
        engine.verify_remediation(executed["id"], "bob", log_text="", settings=settings())


def test_full_audit_trail(isolated_db):
    executed = approve_and_execute(make_incident())
    engine.verify_remediation(
        executed["id"], "bob", log_text=healthy_logs(), now=T0 + timedelta(seconds=61),
        settings=settings(),
    )

    events = store.list_incident_events(executed["incident_id"])
    types = [e["event_type"] for e in events]
    assert types == [
        "detected", "remediation_approved", "status_changed",
        "remediation_executed", "remediation_verification", "status_changed",
    ]
    assert {e["actor"] for e in events[1:]} == {"alice", "bob"}


def test_unknown_remediation_id(isolated_db):
    with pytest.raises(engine.RemediationNotFoundError):
        engine.get_remediation(999)
