"""Safe, human-approved, simulated remediation.

Lifecycle of a remediation record (``remediation_actions`` table)::

    recommend (not stored) -> approved | rejected
    approved -> executing -> executed | execution_failed
    approved -> cancelled | expired
    executed -> verified | verification_failed (re-verification allowed)

Safety rules enforced here, not only in the UI:

* Recommendations come only from the allowlisted catalog, selected by the
  incident's rule-based technical category. LLM output (hypotheses,
  recommended checks) is shown as context but never chooses an action,
  a target or a command.
* Approval needs a named engineer and an explicit confirmation; High-risk
  actions also need a written justification.
* Execution needs a valid, unexpired approval, an open incident, an
  allowlisted action/target pair, and respects a per-target cooldown and a
  per-incident execution limit. The approved -> executing transition is
  atomic, so an approval is executed at most once.
* Execution runs a fixed handler in :mod:`simulated_environment`; nothing
  touches real infrastructure.
* Recovery is verified against the simulated health state *and* the real
  service logs written after execution. Only a human closes the incident.

Every decision, execution and verification is written to SQLite and to
the incident timeline.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from incident_copilot.config import (
    RemediationSettings,
    get_detection_settings,
    get_remediation_settings,
)
from incident_copilot.db import transaction, utc_now
from incident_copilot.incident_classifier import classify_incident
from incident_copilot.incident_store import (
    CLOSED_STATUSES,
    STATUS_ACKNOWLEDGED,
    STATUS_ACTIVE,
    STATUS_MITIGATED,
    InvalidTransitionError,
    _add_event,
    _fetch,
    _require_actor,
    _row_to_incident,
    change_status,
)
from incident_copilot.log_events import parse_log_text, parse_timestamp
from incident_copilot.remediation_catalog import (
    CATALOG,
    NO_ACTION_REASONS,
    RemediationAction,
    actions_for_category,
    escalate_risk,
)
from incident_copilot.simulated_environment import SimulatedEnvironment
from incident_copilot.technical_classifier import classify_technical

STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_CANCELLED = "cancelled"
STATUS_EXPIRED = "expired"
STATUS_EXECUTING = "executing"
STATUS_EXECUTED = "executed"
STATUS_EXECUTION_FAILED = "execution_failed"
STATUS_VERIFIED = "verified"
STATUS_VERIFICATION_FAILED = "verification_failed"

VERIFIABLE_STATUSES = (STATUS_EXECUTED, STATUS_VERIFICATION_FAILED)

RECOVERED = "recovered"
NOT_RECOVERED = "not_recovered"
PENDING = "pending"
INCONCLUSIVE = "inconclusive"

# The database that belongs to each simulated service.
SERVICE_DATABASES = {"payment-api": "payment-db"}

MAX_EVIDENCE_LINES = 5


class RemediationError(ValueError):
    """A remediation request violated a safety rule."""


class RemediationNotAllowedError(RemediationError):
    """The action is not allowed in the current state."""


class ApprovalRequiredError(RemediationError):
    """Explicit engineer approval (or justification) is missing."""


class ApprovalExpiredError(RemediationError):
    """The approval is too old to be executed."""


class RemediationNotFoundError(LookupError):
    """Raised when a remediation id does not exist."""


# --------------------------------------------------------------------------
# Recommendations
# --------------------------------------------------------------------------


def _technical(incident: dict, report: dict | None) -> dict:
    """Rule-based classification: from the report if present, else recomputed."""
    technical = (report or {}).get("technical_classification")
    if isinstance(technical, dict) and technical.get("category"):
        return technical
    return classify_technical(list(incident.get("evidence") or []))


def _resolve_target(
    action: RemediationAction, incident: dict, technical: dict
) -> tuple[str | None, str]:
    """Pick the simulated target; return (target, reason-if-none)."""
    service = str(incident.get("service") or "")
    if action.action_id == "restart_payment_service":
        candidate = service
    elif action.action_id == "recover_database_connectivity":
        candidate = SERVICE_DATABASES.get(service, "")
    elif action.action_id == "recover_dependency":
        named = [str(d) for d in technical.get("affected_dependencies") or []]
        allowed = [d for d in named if d in action.allowed_targets]
        if not allowed:
            return None, (
                "no dependency in the simulated allowlist is named in the logs"
                if not named
                else f"dependency {', '.join(named)} is not in the simulated allowlist"
            )
        candidate = allowed[0]
    else:  # pragma: no cover - every catalog action is handled above
        candidate = ""
    if candidate not in action.allowed_targets:
        return None, f"'{candidate or service}' is not an allowed target"
    return candidate, ""


def _category_evidence(technical: dict, category: str, incident: dict) -> list[str]:
    for item in technical.get("categories") or []:
        if item.get("category") == category and item.get("evidence"):
            return list(item["evidence"])[:MAX_EVIDENCE_LINES]
    return list(incident.get("evidence") or [])[-MAX_EVIDENCE_LINES:]


def _previous_failures(incident_id: int | None, action_id: str) -> int:
    if incident_id is None:
        return 0
    with transaction() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS n FROM remediation_actions
            WHERE incident_id = ? AND action_id = ? AND status IN (?, ?)
            """,
            (incident_id, action_id, STATUS_EXECUTION_FAILED,
             STATUS_VERIFICATION_FAILED),
        ).fetchone()
    return int(row["n"])


def _build_recommendation(
    action: RemediationAction,
    incident: dict,
    technical: dict,
    category: str,
    basis: str,
) -> tuple[dict | None, str]:
    target, why_not = _resolve_target(action, incident, technical)
    if target is None:
        return None, f"{action.title} was not offered: {why_not}."

    risk = action.risk_level
    risk_reasons: list[str] = []
    confidence = str(technical.get("confidence") or "none")
    if technical.get("ambiguous") or confidence in ("low", "none"):
        risk = escalate_risk(risk)
        risk_reasons.append(
            f"Rule-based classification is uncertain (confidence: {confidence}"
            f"{', ambiguous' if technical.get('ambiguous') else ''})."
        )
    if basis == "runner_up":
        risk = escalate_risk(risk)
        risk_reasons.append(
            f"'{category}' is only the runner-up category for this evidence."
        )
    failures = _previous_failures(incident.get("id"), action.action_id)
    if failures:
        risk = escalate_risk(risk)
        risk_reasons.append(
            f"This action already failed or did not restore service "
            f"{failures} time(s) for this incident."
        )

    evidence = _category_evidence(technical, category, incident)
    basis_text = (
        "the primary rule-based category"
        if basis == "primary"
        else "the runner-up rule-based category (evidence is ambiguous)"
    )
    reason = (
        f"'{category}' is {basis_text} ({confidence} confidence), supported "
        f"by {len(evidence)} log line(s). '{action.title}' is the predefined "
        f"action for this category, targeting {target}."
    )
    return {
        "action_id": action.action_id,
        "title": action.title,
        "description": action.description,
        "category": category,
        "basis": basis,
        "target": target,
        "risk_level": risk,
        "base_risk_level": action.risk_level,
        "risk_reasons": risk_reasons,
        "requires_justification": risk == "High",
        "reason": reason,
        "expected_outcome": action.expected_outcome,
        "risks": list(action.risks),
        "preconditions": list(action.preconditions),
        "rollback": action.rollback,
        "evidence": evidence,
        "simulated": True,
    }, ""


def recommend_remediations(incident: dict, report: dict | None = None) -> dict:
    """Recommend allowlisted simulated actions for an incident.

    The action set depends only on the rule-based technical category
    (plus the runner-up when the evidence is ambiguous). An AI report adds
    context (related hypotheses, root-cause status) but never selects or
    changes an action.
    """
    technical = _technical(incident, report)
    stored = incident.get("technical_category")
    category = (
        stored if stored and stored != "unknown"
        else str(technical.get("category") or "unknown")
    )

    notes: list[str] = []
    recommendations: list[dict] = []
    seen: set[str] = set()

    candidates = [(category, "primary")]
    ranked = [item.get("category") for item in technical.get("categories") or []]
    if technical.get("ambiguous"):
        runner_up = next((c for c in ranked if c and c != category), None)
        if runner_up:
            candidates.append((runner_up, "runner_up"))

    for candidate_category, basis in candidates:
        for action in actions_for_category(candidate_category):
            if action.action_id in seen:
                continue
            seen.add(action.action_id)
            recommendation, skipped = _build_recommendation(
                action, incident, technical, candidate_category, basis
            )
            if recommendation:
                recommendations.append(recommendation)
            else:
                notes.append(skipped)

    no_action_reason = None
    if not recommendations:
        no_action_reason = NO_ACTION_REASONS.get(
            category,
            f"No predefined simulated action applies to '{category}'. "
            "Manual investigation is required.",
        )

    provenance = classify_incident(list(incident.get("evidence") or []))
    if provenance["classification"] in ("simulated", "mixed"):
        notes.append(
            "The evidence includes injected failures (reason=simulated_failure). "
            "Simulated actions do not stop the traffic simulator, so recovery "
            "can only be verified once the failure scenario stops."
        )

    related_hypotheses: list[dict] = []
    if report:
        verification = report.get("root_cause_verification") or {}
        if not verification.get("confirmed", report.get("root_cause_confirmed")):
            notes.append(
                "The AI investigation did not confirm a root cause; these "
                "actions address the rule-based category, not a confirmed cause."
            )
        for cause in report.get("possible_causes") or []:
            if isinstance(cause, dict) and cause.get("hypothesis"):
                related_hypotheses.append({
                    "hypothesis": str(cause["hypothesis"]),
                    "confidence": cause.get("confidence", "Not assessed"),
                    "grounding": cause.get("grounding", "unknown"),
                })
    else:
        notes.append(
            "No AI investigation has been run; recommendations are based on "
            "rule-based classification only."
        )

    return {
        "category": category,
        "classification_confidence": technical.get("confidence"),
        "ambiguous": bool(technical.get("ambiguous")),
        "recommendations": recommendations,
        "no_action_reason": no_action_reason,
        "notes": notes,
        "related_hypotheses": related_hypotheses,
    }


# --------------------------------------------------------------------------
# Persistence helpers
# --------------------------------------------------------------------------


def _row_to_remediation(row) -> dict:
    item = dict(row)
    item["recommendation"] = json.loads(item.pop("recommendation_json") or "{}")
    raw_result = item.pop("execution_result_json")
    item["execution_result"] = json.loads(raw_result) if raw_result else None
    return item


def _fetch_remediation(connection, remediation_id: int):
    row = connection.execute(
        "SELECT * FROM remediation_actions WHERE id = ?", (remediation_id,)
    ).fetchone()
    if row is None:
        raise RemediationNotFoundError(f"Remediation {remediation_id} not found")
    return row


def _parse_time(value: str | None) -> datetime | None:
    return parse_timestamp(value) if value else None


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def get_remediation(remediation_id: int) -> dict:
    """Return one remediation record with its verification history."""
    with transaction() as connection:
        item = _row_to_remediation(_fetch_remediation(connection, remediation_id))
    item["verifications"] = list_verifications(remediation_id)
    return item


def list_remediations(incident_id: int) -> list[dict]:
    """Return an incident's remediation records, newest first."""
    with transaction() as connection:
        rows = connection.execute(
            "SELECT * FROM remediation_actions WHERE incident_id = ? "
            "ORDER BY id DESC",
            (incident_id,),
        ).fetchall()
    items = [_row_to_remediation(row) for row in rows]
    for item in items:
        item["verifications"] = list_verifications(item["id"])
    return items


def list_verifications(remediation_id: int) -> list[dict]:
    """Return verification attempts for a remediation, oldest first."""
    with transaction() as connection:
        rows = connection.execute(
            "SELECT * FROM remediation_verifications WHERE remediation_id = ? "
            "ORDER BY id ASC",
            (remediation_id,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json") or "{}")
        result.append(item)
    return result


def _open_incident(connection, incident_id: int) -> dict:
    incident = _row_to_incident(_fetch(connection, incident_id))
    if incident["status"] in CLOSED_STATUSES:
        raise RemediationNotAllowedError(
            f"Incident {incident_id} is {incident['status']}; "
            "remediation is only allowed on open incidents."
        )
    return incident


# --------------------------------------------------------------------------
# Decisions
# --------------------------------------------------------------------------


def approve_remediation(
    incident_id: int,
    action_id: str,
    actor: str,
    confirm: bool,
    justification: str = "",
    report: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Record an engineer's explicit approval of a recommended action.

    The recommendation is recomputed here from the catalog, so only an
    action recommended for this incident can be approved.
    """
    actor = _require_actor(actor)
    if confirm is not True:
        raise ApprovalRequiredError(
            "Explicit confirmation is required to approve a remediation."
        )
    if action_id not in CATALOG:
        raise RemediationNotAllowedError(
            f"'{action_id}' is not in the remediation allowlist."
        )

    with transaction() as connection:
        incident = _open_incident(connection, incident_id)
    recommendations = recommend_remediations(incident, report)["recommendations"]
    recommendation = next(
        (r for r in recommendations if r["action_id"] == action_id), None
    )
    if recommendation is None:
        raise RemediationNotAllowedError(
            f"'{action_id}' is not recommended for incident {incident_id}."
        )
    justification = (justification or "").strip()
    if recommendation["requires_justification"] and not justification:
        raise ApprovalRequiredError(
            "High-risk actions require a written justification."
        )

    timestamp = _now(now).isoformat()
    with transaction() as connection:
        _open_incident(connection, incident_id)
        pending = connection.execute(
            "SELECT id FROM remediation_actions WHERE incident_id = ? "
            "AND action_id = ? AND status IN (?, ?)",
            (incident_id, action_id, STATUS_APPROVED, STATUS_EXECUTING),
        ).fetchone()
        if pending:
            raise RemediationNotAllowedError(
                f"Remediation {pending['id']} for '{action_id}' is already "
                "approved and awaiting execution."
            )
        cursor = connection.execute(
            """
            INSERT INTO remediation_actions (
                incident_id, action_id, target, risk_level, status,
                recommendation_json, decided_by, decided_at, decision_note,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id, action_id, recommendation["target"],
                recommendation["risk_level"], STATUS_APPROVED,
                json.dumps(recommendation), actor, timestamp, justification,
                timestamp, timestamp,
            ),
        )
        remediation_id = int(cursor.lastrowid)
        _add_event(
            connection, incident_id, "remediation_approved", actor,
            f"Approved simulated action '{recommendation['title']}' on "
            f"{recommendation['target']} (risk {recommendation['risk_level']}).",
            {"remediation_id": remediation_id, "action_id": action_id,
             "justification": justification},
        )

    if incident["status"] == STATUS_ACTIVE:
        change_status(
            incident_id, STATUS_ACKNOWLEDGED, actor,
            note=f"Acknowledged by approving remediation {remediation_id}.",
        )
    return get_remediation(remediation_id)


def reject_remediation(
    incident_id: int,
    action_id: str,
    actor: str,
    reason: str,
    report: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Record that an engineer rejected a recommended action."""
    actor = _require_actor(actor)
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("A reason is required to reject a remediation.")
    if action_id not in CATALOG:
        raise RemediationNotAllowedError(
            f"'{action_id}' is not in the remediation allowlist."
        )
    with transaction() as connection:
        incident = _row_to_incident(_fetch(connection, incident_id))
    recommendation = next(
        (r for r in recommend_remediations(incident, report)["recommendations"]
         if r["action_id"] == action_id),
        {"action_id": action_id, "title": CATALOG[action_id].title,
         "target": "", "risk_level": CATALOG[action_id].risk_level},
    )

    timestamp = _now(now).isoformat()
    with transaction() as connection:
        cursor = connection.execute(
            """
            INSERT INTO remediation_actions (
                incident_id, action_id, target, risk_level, status,
                recommendation_json, decided_by, decided_at, decision_note,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                incident_id, action_id, recommendation["target"],
                recommendation["risk_level"], STATUS_REJECTED,
                json.dumps(recommendation), actor, timestamp, reason,
                timestamp, timestamp,
            ),
        )
        remediation_id = int(cursor.lastrowid)
        _add_event(
            connection, incident_id, "remediation_rejected", actor,
            f"Rejected simulated action '{recommendation['title']}': {reason}",
            {"remediation_id": remediation_id, "action_id": action_id},
        )
    return get_remediation(remediation_id)


def cancel_remediation(remediation_id: int, actor: str, reason: str = "") -> dict:
    """Withdraw an approval that has not been executed."""
    actor = _require_actor(actor)
    with transaction() as connection:
        row = _fetch_remediation(connection, remediation_id)
        cursor = connection.execute(
            "UPDATE remediation_actions SET status = ?, updated_at = ? "
            "WHERE id = ? AND status = ?",
            (STATUS_CANCELLED, utc_now(), remediation_id, STATUS_APPROVED),
        )
        if not cursor.rowcount:
            raise RemediationNotAllowedError(
                f"Remediation {remediation_id} is {row['status']}; only "
                "approved remediations can be cancelled."
            )
        _add_event(
            connection, row["incident_id"], "remediation_cancelled", actor,
            (reason or "").strip() or "Approval withdrawn before execution.",
            {"remediation_id": remediation_id, "action_id": row["action_id"]},
        )
    return get_remediation(remediation_id)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------


def _check_execution_allowed(
    connection, row, settings: RemediationSettings, now: datetime
) -> None:
    """Raise if the approved remediation must not run now."""
    _open_incident(connection, row["incident_id"])

    action = CATALOG.get(row["action_id"])
    if action is None or row["target"] not in action.allowed_targets:
        raise RemediationNotAllowedError(
            f"'{row['action_id']}' on '{row['target']}' is not an allowlisted "
            "action/target pair."
        )

    executions = connection.execute(
        "SELECT COUNT(*) AS n FROM remediation_actions "
        "WHERE incident_id = ? AND executed_at IS NOT NULL",
        (row["incident_id"],),
    ).fetchone()["n"]
    if executions >= settings.max_executions_per_incident:
        raise RemediationNotAllowedError(
            f"Incident {row['incident_id']} already had {executions} "
            f"remediation execution(s); the limit is "
            f"{settings.max_executions_per_incident}."
        )

    if settings.action_cooldown_seconds:
        cutoff = (now - timedelta(seconds=settings.action_cooldown_seconds))
        recent = connection.execute(
            "SELECT executed_at FROM remediation_actions WHERE action_id = ? "
            "AND target = ? AND executed_at IS NOT NULL "
            "ORDER BY executed_at DESC LIMIT 1",
            (row["action_id"], row["target"]),
        ).fetchone()
        last = _parse_time(recent["executed_at"]) if recent else None
        if last and last > cutoff:
            raise RemediationNotAllowedError(
                f"'{row['action_id']}' ran on {row['target']} at "
                f"{recent['executed_at']}; wait "
                f"{settings.action_cooldown_seconds}s between executions."
            )


def execute_remediation(
    remediation_id: int,
    actor: str,
    environment: SimulatedEnvironment | None = None,
    settings: RemediationSettings | None = None,
    now: datetime | None = None,
) -> dict:
    """Execute an approved remediation in the simulated environment.

    Returns the updated record. A failing simulated action is recorded as
    ``execution_failed`` rather than raised; safety-rule violations raise
    :class:`RemediationError`.
    """
    actor = _require_actor(actor)
    settings = settings or get_remediation_settings()
    environment = environment or SimulatedEnvironment(
        settings.simulated_failure_actions
    )
    moment = _now(now)

    expired = False
    with transaction() as connection:
        row = _fetch_remediation(connection, remediation_id)
        if row["status"] != STATUS_APPROVED:
            raise RemediationNotAllowedError(
                f"Remediation {remediation_id} is {row['status']}; only an "
                "approved remediation can be executed."
            )
        approved_at = _parse_time(row["decided_at"])
        if approved_at is None or (
            moment - approved_at
        ).total_seconds() > settings.approval_ttl_seconds:
            connection.execute(
                "UPDATE remediation_actions SET status = ?, updated_at = ? "
                "WHERE id = ?",
                (STATUS_EXPIRED, moment.isoformat(), remediation_id),
            )
            _add_event(
                connection, row["incident_id"], "remediation_expired", actor,
                f"Approval for remediation {remediation_id} expired after "
                f"{settings.approval_ttl_seconds}s; re-approval required.",
                {"remediation_id": remediation_id},
            )
            expired = True
        else:
            _check_execution_allowed(connection, row, settings, moment)
            claimed = connection.execute(
                "UPDATE remediation_actions SET status = ?, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (STATUS_EXECUTING, moment.isoformat(), remediation_id,
                 STATUS_APPROVED),
            ).rowcount
            if not claimed:
                raise RemediationNotAllowedError(
                    f"Remediation {remediation_id} is already being executed."
                )
    if expired:
        raise ApprovalExpiredError(
            f"Approval for remediation {remediation_id} has expired; "
            "approve it again before executing."
        )

    try:
        result = environment.run(row["action_id"], row["target"])
        status, event_type = STATUS_EXECUTED, "remediation_executed"
        message = (
            f"Executed simulated action '{row['action_id']}' on "
            f"{row['target']}; verification pending."
        )
    except Exception as error:  # recorded, never left in 'executing'
        result = {
            "simulated": True,
            "action_id": row["action_id"],
            "target": row["target"],
            "error": str(error),
            "error_type": type(error).__name__,
        }
        status, event_type = STATUS_EXECUTION_FAILED, "remediation_execution_failed"
        message = f"Simulated action '{row['action_id']}' failed: {error}"

    with transaction() as connection:
        connection.execute(
            """
            UPDATE remediation_actions
            SET status = ?, executed_by = ?, executed_at = ?,
                execution_result_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, actor, moment.isoformat(), json.dumps(result), utc_now(),
             remediation_id),
        )
        _add_event(
            connection, row["incident_id"], event_type, actor, message,
            {"remediation_id": remediation_id, "action_id": row["action_id"],
             "target": row["target"]},
        )
    return get_remediation(remediation_id)


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------


def evaluate_recovery(
    service: str,
    executed_at: datetime,
    log_text: str,
    now: datetime,
    health: dict,
    settings: RemediationSettings,
    latency_threshold_ms: float,
) -> dict:
    """Decide whether the service recovered after a simulated execution.

    Looks only at ``service`` log lines in the most recent observation
    window: after ``executed_at`` and no older than
    ``verification_window_seconds`` before ``now``. Re-verifying later
    therefore reflects the service's current behaviour.

    Returns ``recovered`` when the simulated health check passes, errors
    and slow requests stay within ``verification_max_errors``, at least
    ``verification_min_successes`` requests succeeded and a full window has
    elapsed since execution. Errors fail immediately; otherwise the result
    is ``pending`` (window still open) or ``inconclusive`` (too little
    traffic).
    """
    window_start = max(
        executed_at, now - timedelta(seconds=settings.verification_window_seconds)
    )
    events = [
        event for event in parse_log_text(log_text or "")
        if event.service == service and window_start < event.timestamp <= now
    ]
    errors = [
        e for e in events
        if e.is_error or (e.status_code is not None and e.status_code >= 500)
    ]
    slow = [
        e for e in events
        if e not in errors
        and e.latency_ms is not None and e.latency_ms >= latency_threshold_ms
    ]
    successes = [
        e for e in events
        if e not in errors and e not in slow
        and e.status_code is not None and e.status_code < 400
    ]
    degraded = len(errors) + len(slow)
    elapsed = max(0.0, (now - executed_at).total_seconds())
    window_complete = elapsed >= settings.verification_window_seconds

    checks = [
        {"check": "simulated_health",
         "passed": bool(health.get("healthy")),
         "detail": f"Simulated component {health.get('component')} reports "
                   f"'{health.get('status')}'."},
        {"check": "no_new_errors",
         "passed": degraded <= settings.verification_max_errors,
         "detail": f"{len(errors)} error(s) and {len(slow)} slow request(s) "
                   f"since execution (allowed: {settings.verification_max_errors})."},
        {"check": "successful_traffic",
         "passed": len(successes) >= settings.verification_min_successes,
         "detail": f"{len(successes)} successful request(s) since execution "
                   f"(required: {settings.verification_min_successes})."},
        {"check": "observation_window",
         "passed": window_complete,
         "detail": f"{elapsed:.0f}s of {settings.verification_window_seconds}s "
                   "observed."},
    ]

    if not health.get("healthy") or degraded > settings.verification_max_errors:
        status = NOT_RECOVERED
        summary = "Service has not recovered: " + (
            "the simulated health check failed."
            if not health.get("healthy")
            else "new errors or slow requests appeared after execution."
        )
    elif window_complete and len(successes) >= settings.verification_min_successes:
        status = RECOVERED
        summary = (
            "Recovery verified: healthy simulated component, no new errors and "
            "enough successful requests during the observation window."
        )
    elif window_complete:
        status = INCONCLUSIVE
        summary = (
            "Inconclusive: no errors, but too few successful requests were "
            "logged to confirm recovery."
        )
    else:
        status = PENDING
        summary = (
            "Pending: no errors so far; keep observing until the window ends."
        )

    return {
        "status": status,
        "summary": summary,
        "checks": checks,
        "error_count": len(errors),
        "slow_request_count": len(slow),
        "success_count": len(successes),
        "elapsed_seconds": round(elapsed, 1),
        "window_seconds": settings.verification_window_seconds,
        "error_lines": [e.line for e in (errors + slow)][:MAX_EVIDENCE_LINES],
        "simulated_health": health,
    }


def verify_remediation(
    remediation_id: int,
    actor: str,
    log_text: str | None = None,
    now: datetime | None = None,
    environment: SimulatedEnvironment | None = None,
    settings: RemediationSettings | None = None,
) -> dict:
    """Check service recovery after execution and record the result.

    Verification can be repeated while the result is pending, inconclusive
    or failed. On verified recovery the incident moves to ``Mitigated``
    (when that transition is allowed); resolving it stays a human decision.
    """
    actor = _require_actor(actor)
    settings = settings or get_remediation_settings()
    environment = environment or SimulatedEnvironment()
    moment = _now(now)

    with transaction() as connection:
        row = _fetch_remediation(connection, remediation_id)
        if row["status"] not in VERIFIABLE_STATUSES:
            raise RemediationNotAllowedError(
                f"Remediation {remediation_id} is {row['status']}; only an "
                "executed remediation can be verified."
            )
        incident = _row_to_incident(_fetch(connection, row["incident_id"]))

    if log_text is None:
        from incident_copilot.monitor import load_payment_api_logs

        log_text = load_payment_api_logs()

    executed_at = _parse_time(row["executed_at"]) or moment
    result = evaluate_recovery(
        incident["service"],
        executed_at,
        log_text,
        moment,
        environment.health_check(row["target"]),
        settings,
        get_detection_settings().latency_threshold_ms,
    )

    new_status = {
        RECOVERED: STATUS_VERIFIED,
        NOT_RECOVERED: STATUS_VERIFICATION_FAILED,
    }.get(result["status"], row["status"])

    with transaction() as connection:
        connection.execute(
            "INSERT INTO remediation_verifications "
            "(remediation_id, status, checked_by, checked_at, details_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (remediation_id, result["status"], actor, moment.isoformat(),
             json.dumps(result, default=str)),
        )
        connection.execute(
            """
            UPDATE remediation_actions
            SET status = ?, verification_status = ?, verified_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (new_status, result["status"], moment.isoformat(), utc_now(),
             remediation_id),
        )
        _add_event(
            connection, row["incident_id"], "remediation_verification", actor,
            f"Verification of remediation {remediation_id}: {result['summary']}",
            {"remediation_id": remediation_id, "status": result["status"]},
        )

    if result["status"] == RECOVERED and incident["status"] != STATUS_MITIGATED:
        try:
            change_status(
                row["incident_id"], STATUS_MITIGATED, actor,
                note=f"Mitigated: remediation {remediation_id} verified recovery.",
            )
        except InvalidTransitionError:
            pass  # e.g. still Active; leave the status to the engineer

    record = get_remediation(remediation_id)
    record["verification"] = result
    return record
