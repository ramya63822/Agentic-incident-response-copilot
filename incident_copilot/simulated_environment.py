"""Simulated infrastructure that remediation actions operate on.

**Nothing in this module touches real infrastructure.** There are no shell
commands, process signals, network calls or cloud APIs. Each allowlisted
action has a fixed Python handler that updates a row in the
``simulated_components`` SQLite table and returns the steps it "performed".
Restarting the simulated payment service does not restart the FastAPI
process, and it does not stop failures injected by ``traffic_simulator.py``;
recovery is therefore verified separately against the real log evidence.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from incident_copilot.db import transaction, utc_now

HEALTHY = "healthy"
DEGRADED = "degraded"
UNKNOWN = "unknown"

# Every component an action may target. Anything else is rejected.
SIMULATED_COMPONENTS: dict[str, str] = {
    "payment-api": "service",
    "payment-db": "database",
    "fraud-check": "dependency",
}


class SimulatedActionError(RuntimeError):
    """Raised when a simulated action fails."""


class UnknownSimulatedActionError(LookupError):
    """Raised for an action id that has no registered handler."""


@dataclass(frozen=True)
class ComponentState:
    """Current simulated state of a component."""

    name: str
    kind: str
    status: str
    restart_count: int
    last_action: str | None
    last_action_at: str | None


def _validate_target(target: str) -> str:
    if target not in SIMULATED_COMPONENTS:
        raise SimulatedActionError(
            f"'{target}' is not a simulated component; refusing to act."
        )
    return target


def _restart_payment_service(env: SimulatedEnvironment, target: str) -> list[str]:
    return [
        f"Drained simulated traffic from {target}.",
        f"Stopped simulated {target} worker processes.",
        f"Started simulated {target} worker processes.",
        f"Simulated readiness probe for {target} returned healthy.",
    ]


def _recover_database_connectivity(
    env: SimulatedEnvironment, target: str
) -> list[str]:
    return [
        f"Closed idle and leaked connections in the simulated {target} pool.",
        f"Re-established the simulated {target} connection pool.",
        f"Simulated 'SELECT 1' probe against {target} succeeded.",
    ]


def _recover_dependency(env: SimulatedEnvironment, target: str) -> list[str]:
    return [
        f"Reset the simulated circuit breaker for {target}.",
        f"Refreshed simulated client connections to {target}.",
        f"Simulated health probe for {target} succeeded.",
    ]


ActionHandler = Callable[["SimulatedEnvironment", str], list[str]]

# The allowlist of executable behaviour. Keys must match the remediation
# catalog; nothing outside this mapping can ever be executed.
ACTION_HANDLERS: dict[str, ActionHandler] = {
    "restart_payment_service": _restart_payment_service,
    "recover_database_connectivity": _recover_database_connectivity,
    "recover_dependency": _recover_dependency,
}


class SimulatedEnvironment:
    """Simulated component state stored in SQLite.

    ``failing_actions`` makes the listed action ids fail, so the failure
    path can be demonstrated and tested.
    """

    def __init__(self, failing_actions: Iterable[str] = ()) -> None:
        self.failing_actions = frozenset(failing_actions)

    def get_component(self, name: str) -> ComponentState:
        """Return the simulated state of ``name`` (``unknown`` if unseen)."""
        _validate_target(name)
        with transaction() as connection:
            row = connection.execute(
                "SELECT * FROM simulated_components WHERE name = ?", (name,)
            ).fetchone()
        if row is None:
            return ComponentState(
                name, SIMULATED_COMPONENTS[name], UNKNOWN, 0, None, None
            )
        return ComponentState(
            row["name"], row["kind"], row["status"], row["restart_count"],
            row["last_action"], row["last_action_at"],
        )

    def health_check(self, name: str) -> dict:
        """Simulated health probe; reads simulated state only."""
        state = self.get_component(name)
        return {
            "component": name,
            "healthy": state.status == HEALTHY,
            "status": state.status,
            "simulated": True,
        }

    def _set_state(self, name: str, status: str, action_id: str) -> None:
        now = utc_now()
        with transaction() as connection:
            connection.execute(
                """
                INSERT INTO simulated_components (
                    name, kind, status, restart_count,
                    last_action, last_action_at, updated_at
                ) VALUES (?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    status = excluded.status,
                    restart_count = restart_count + 1,
                    last_action = excluded.last_action,
                    last_action_at = excluded.last_action_at,
                    updated_at = excluded.updated_at
                """,
                (name, SIMULATED_COMPONENTS[name], status, action_id, now, now),
            )

    def run(self, action_id: str, target: str) -> dict:
        """Run an allowlisted simulated action against a simulated target.

        Raises :class:`UnknownSimulatedActionError` for unregistered actions
        and :class:`SimulatedActionError` when the simulated action fails.
        """
        handler = ACTION_HANDLERS.get(action_id)
        if handler is None:
            raise UnknownSimulatedActionError(
                f"Action '{action_id}' is not in the simulated action allowlist."
            )
        _validate_target(target)
        before = self.get_component(target)
        if action_id in self.failing_actions:
            self._set_state(target, DEGRADED, action_id)
            raise SimulatedActionError(
                f"Simulated failure while running '{action_id}' on {target} "
                "(configured with IRC_SIMULATE_REMEDIATION_FAILURE)."
            )
        steps = handler(self, target)
        self._set_state(target, HEALTHY, action_id)
        after = self.get_component(target)
        return {
            "simulated": True,
            "action_id": action_id,
            "target": target,
            "steps": steps,
            "state_before": before.status,
            "state_after": after.status,
        }
