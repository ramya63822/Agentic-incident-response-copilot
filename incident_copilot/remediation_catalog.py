"""Predefined, allowlisted remediation actions (all simulated).

The catalog is the *only* source of executable remediation. Recommendations
select entries by the incident's rule-based technical category; free text
from the LLM (hypotheses, recommended checks) is never turned into an
action, a target or a command.

Categories without a safe automated action (authentication failures, rate
limiting, unknown) deliberately map to nothing: restarting or reconnecting
does not fix bad credentials and can make throttling worse.
"""

from __future__ import annotations

from dataclasses import dataclass

RISK_LEVELS = ("Low", "Medium", "High")


@dataclass(frozen=True)
class RemediationAction:
    """One allowlisted simulated remediation action."""

    action_id: str
    title: str
    description: str
    categories: tuple[str, ...]
    allowed_targets: tuple[str, ...]
    risk_level: str
    expected_outcome: str
    risks: tuple[str, ...]
    preconditions: tuple[str, ...]
    rollback: str
    simulated: bool = True


CATALOG: dict[str, RemediationAction] = {
    action.action_id: action
    for action in (
        RemediationAction(
            action_id="restart_payment_service",
            title="Restart payment service (simulated)",
            description=(
                "Drain traffic, restart the simulated payment-api workers "
                "and wait for the readiness probe."
            ),
            categories=(
                "payment_failure",
                "application_server_failure",
                "resource_exhaustion",
            ),
            allowed_targets=("payment-api",),
            risk_level="Medium",
            expected_outcome=(
                "Worker state, leaked resources and stuck requests are "
                "cleared; payment requests succeed again if the fault was "
                "inside the service process."
            ),
            risks=(
                "In-flight payments are interrupted during the restart.",
                "Does not fix faults in the database, dependencies or the "
                "deployed code; errors will return if the cause is external.",
                "Restarting can hide evidence held in process memory.",
            ),
            preconditions=(
                "Current logs show errors originating in payment-api.",
                "No deployment is in progress.",
            ),
            rollback="None needed; a restart does not change configuration.",
        ),
        RemediationAction(
            action_id="recover_database_connectivity",
            title="Recover database connectivity (simulated)",
            description=(
                "Close leaked connections and re-establish the simulated "
                "payment-db connection pool, then probe with a test query."
            ),
            categories=("database_failure",),
            allowed_targets=("payment-db",),
            risk_level="Medium",
            expected_outcome=(
                "The connection pool is rebuilt and database timeouts stop "
                "if they were caused by pool exhaustion or stale connections."
            ),
            risks=(
                "Queries in progress on closed connections fail.",
                "A reconnect burst adds load to an already struggling database.",
                "Does not fix database-side outages, locks or slow queries.",
            ),
            preconditions=(
                "Current logs show database connection errors or timeouts.",
                "The database itself is believed to be reachable.",
            ),
            rollback="None needed; pool settings are not changed.",
        ),
        RemediationAction(
            action_id="recover_dependency",
            title="Recover upstream dependency connection (simulated)",
            description=(
                "Reset the simulated circuit breaker and refresh client "
                "connections to the named upstream dependency."
            ),
            categories=("dependency_timeout", "network_failure"),
            allowed_targets=("fraud-check",),
            risk_level="Low",
            expected_outcome=(
                "Requests to the dependency are retried on fresh "
                "connections; timeouts stop if they were caused by stale "
                "connections or an open circuit breaker."
            ),
            risks=(
                "If the dependency is still unhealthy, closing the circuit "
                "breaker sends traffic to it again and timeouts resume.",
                "Does not fix an outage inside the dependency.",
            ),
            preconditions=(
                "Current logs name the dependency that is timing out.",
            ),
            rollback="The circuit breaker reopens automatically on new failures.",
        ),
    )
}

NO_ACTION_REASONS: dict[str, str] = {
    "authentication_failure": (
        "Authentication failures need credential or permission changes, "
        "which are never automated here."
    ),
    "rate_limiting": (
        "Rate limiting is not fixed by restarts or reconnects, which can "
        "increase request volume and make throttling worse."
    ),
    "unknown": (
        "The failure category is unknown, so no predefined action is known "
        "to be safe. Manual investigation is required."
    ),
}


def actions_for_category(category: str | None) -> list[RemediationAction]:
    """Catalog entries applicable to a technical category."""
    return [
        action for action in CATALOG.values()
        if category and category in action.categories
    ]


def escalate_risk(level: str) -> str:
    """Raise a risk level by one step (capped at High)."""
    index = RISK_LEVELS.index(level) if level in RISK_LEVELS else 0
    return RISK_LEVELS[min(index + 1, len(RISK_LEVELS) - 1)]
