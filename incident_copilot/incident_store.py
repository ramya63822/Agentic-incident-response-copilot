"""Persist incidents in SQLite and manage their lifecycle.

Responsibilities:

* **Deduplication** - a detection is merged into the open incident with the
  same *fingerprint* (``service|technical_category``) instead of creating a
  duplicate. Evidence is unioned (capped) and severity only escalates.
* **Correlation** - incidents for the same service whose activity falls
  within ``correlation_window_seconds`` share a ``correlation_id``.
* **Human-in-the-loop lifecycle** - engineers acknowledge, investigate,
  mitigate and resolve incidents through validated status transitions.
  Every change is written to the ``incident_events`` timeline.

Automatic recovery only applies to incidents nobody has acknowledged yet;
once a human owns an incident, only a human closes it.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from incident_copilot import db
from incident_copilot.db import get_connection, transaction, utc_now  # noqa: F401
from incident_copilot.log_events import parse_timestamp

# Backward-compatible alias; the path itself lives in ``incident_copilot.db``.
DB_PATH = db.DB_PATH

STATUS_ACTIVE = "Active"
STATUS_ACKNOWLEDGED = "Acknowledged"
STATUS_INVESTIGATING = "Investigating"
STATUS_MITIGATED = "Mitigated"
STATUS_RESOLVED = "Resolved"
STATUS_RECOVERED = "Recovered"  # closed automatically after errors stop

OPEN_STATUSES = (
    STATUS_ACTIVE,
    STATUS_ACKNOWLEDGED,
    STATUS_INVESTIGATING,
    STATUS_MITIGATED,
)
CLOSED_STATUSES = (STATUS_RESOLVED, STATUS_RECOVERED)
ALL_STATUSES = OPEN_STATUSES + CLOSED_STATUSES

ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    STATUS_ACTIVE: (STATUS_ACKNOWLEDGED, STATUS_INVESTIGATING, STATUS_RESOLVED),
    STATUS_ACKNOWLEDGED: (STATUS_INVESTIGATING, STATUS_MITIGATED, STATUS_RESOLVED),
    STATUS_INVESTIGATING: (STATUS_MITIGATED, STATUS_RESOLVED),
    STATUS_MITIGATED: (STATUS_INVESTIGATING, STATUS_RESOLVED),
    # Reopening keeps the history and returns ownership to a human.
    STATUS_RESOLVED: (STATUS_INVESTIGATING,),
    STATUS_RECOVERED: (STATUS_INVESTIGATING,),
}

SEVERITY_RANK = {"Low": 0, "Medium": 1, "High": 2, "Critical": 3}

DEFAULT_MAX_EVIDENCE_LINES = 50
DEFAULT_CORRELATION_WINDOW_SECONDS = 300

SYSTEM_ACTOR = "system"


class IncidentNotFoundError(LookupError):
    """Raised when an incident id does not exist."""


class InvalidTransitionError(ValueError):
    """Raised when a status change is not allowed."""


def initialize_database() -> None:
    """Create or upgrade the schema to the latest version."""
    db.run_migrations()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def build_fingerprint(service: str, technical_category: str | None) -> str:
    """Stable deduplication key for a detection."""
    return f"{service}|{technical_category or 'unknown'}"


def _technical_category(incident: dict) -> str:
    technical = incident.get("technical_classification") or {}
    return str(technical.get("category") or technical.get("primary_category") or "unknown")


def _row_to_incident(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["evidence"] = json.loads(item.get("evidence_json") or "[]")
    item["signals"] = json.loads(item.get("signals_json") or "[]")
    return item


def _require_actor(actor: str) -> str:
    actor = (actor or "").strip()
    if not actor:
        raise ValueError("An actor name is required for audit history.")
    return actor


def _merge_evidence(
    existing: list[str], new: list[str], limit: int
) -> tuple[list[str], int]:
    """Union evidence preserving order; return (merged, new_line_count)."""
    seen = set(existing)
    added = [line for line in new if line not in seen]
    merged = sorted(existing + added)
    return merged[-limit:], len(added)


def _add_event(
    connection: sqlite3.Connection,
    incident_id: int,
    event_type: str,
    actor: str,
    message: str = "",
    details: dict | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO incident_events (
            incident_id, event_type, actor, message, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            incident_id,
            event_type,
            actor,
            message,
            json.dumps(details or {}, default=str),
            utc_now(),
        ),
    )


def _fetch(connection: sqlite3.Connection, incident_id: int) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM incidents WHERE id = ?", (incident_id,)
    ).fetchone()
    if row is None:
        raise IncidentNotFoundError(f"Incident {incident_id} not found")
    return row


def _find_correlation_id(
    connection: sqlite3.Connection,
    service: str,
    first_seen: str,
    window_seconds: int,
) -> str | None:
    """Return the correlation id of a recent incident for the same service."""
    start = parse_timestamp(first_seen)
    if start is None:
        return None
    cutoff = (start - timedelta(seconds=window_seconds)).isoformat()
    row = connection.execute(
        """
        SELECT correlation_id FROM incidents
        WHERE service = ? AND last_seen >= ? AND correlation_id IS NOT NULL
        ORDER BY id DESC LIMIT 1
        """,
        (service, cutoff),
    ).fetchone()
    return row["correlation_id"] if row else None


def _closed_covering(
    connection: sqlite3.Connection, fingerprint: str, last_seen: str
) -> sqlite3.Row | None:
    """Return the latest closed incident that already covers this detection.

    The dashboard re-runs detection over a lookback window, so right after
    an incident is resolved the same log lines are detected again. When the
    detection holds no error newer than the closed incident's ``last_seen``
    it is the incident that was just closed, not a recurrence.
    """
    detected_until = parse_timestamp(last_seen)
    if detected_until is None:
        return None
    placeholders = ", ".join("?" for _ in CLOSED_STATUSES)
    row = connection.execute(
        f"""
        SELECT * FROM incidents
        WHERE fingerprint = ? AND status IN ({placeholders})
        ORDER BY id DESC LIMIT 1
        """,
        (fingerprint, *CLOSED_STATUSES),
    ).fetchone()
    if row is None:
        return None
    closed_until = parse_timestamp(row["last_seen"])
    if closed_until is None or detected_until > closed_until:
        return None
    return row


# --------------------------------------------------------------------------
# Detection persistence
# --------------------------------------------------------------------------


def record_incident(
    incident: dict,
    max_evidence_lines: int = DEFAULT_MAX_EVIDENCE_LINES,
    correlation_window_seconds: int = DEFAULT_CORRELATION_WINDOW_SECONDS,
) -> dict:
    """Create an incident or merge a detection into a matching open one.

    Accepts detections from both the original single-signal detector and the
    multi-signal detector (which adds ``signals`` and
    ``technical_classification``).

    A detection with no error newer than the latest closed incident of the
    same fingerprint returns that closed incident unchanged (nothing is
    written); only newer errors open a recurrence.
    """
    now = utc_now()
    service = incident["service"]
    category = _technical_category(incident)
    fingerprint = build_fingerprint(service, category)
    signals = incident.get("signals", [])
    placeholders = ", ".join("?" for _ in OPEN_STATUSES)

    with transaction() as connection:
        existing = connection.execute(
            f"""
            SELECT * FROM incidents
            WHERE fingerprint = ? AND status IN ({placeholders})
            ORDER BY id DESC LIMIT 1
            """,
            (fingerprint, *OPEN_STATUSES),
        ).fetchone()

        if existing:
            incident_id = existing["id"]
            merged, added = _merge_evidence(
                json.loads(existing["evidence_json"]),
                list(incident["evidence"]),
                max_evidence_lines,
            )
            severity = max(
                existing["severity"],
                incident["severity"],
                key=lambda value: SEVERITY_RANK.get(value, -1),
            )
            connection.execute(
                """
                UPDATE incidents
                SET title = ?,
                    severity = ?,
                    error_count = ?,
                    last_seen = MAX(last_seen, ?),
                    evidence_json = ?,
                    signals_json = ?,
                    occurrence_count = occurrence_count + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    incident["title"],
                    severity,
                    incident["error_count"],
                    incident["last_seen"],
                    json.dumps(merged),
                    json.dumps(signals, default=str),
                    1 if added else 0,
                    now,
                    incident_id,
                ),
            )
            if severity != existing["severity"]:
                _add_event(
                    connection, incident_id, "severity_escalated", SYSTEM_ACTOR,
                    f"Severity escalated from {existing['severity']} to {severity}.",
                )
        elif (
            closed := _closed_covering(
                connection, fingerprint, incident["last_seen"]
            )
        ) is not None:
            return _row_to_incident(closed)
        else:
            correlation_id = _find_correlation_id(
                connection, service, incident["first_seen"],
                correlation_window_seconds,
            )
            cursor = connection.execute(
                """
                INSERT INTO incidents (
                    service, title, severity, status,
                    error_count, first_seen, last_seen,
                    evidence_json, created_at, updated_at,
                    fingerprint, technical_category, signals_json,
                    occurrence_count, correlation_id
                )
                VALUES (?, ?, ?, 'Active', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    service,
                    incident["title"],
                    incident["severity"],
                    incident["error_count"],
                    incident["first_seen"],
                    incident["last_seen"],
                    json.dumps(list(incident["evidence"])[-max_evidence_lines:]),
                    now,
                    now,
                    fingerprint,
                    category,
                    json.dumps(signals, default=str),
                    correlation_id,
                ),
            )
            incident_id = int(cursor.lastrowid)
            if correlation_id is None:
                connection.execute(
                    "UPDATE incidents SET correlation_id = ? WHERE id = ?",
                    (f"COR-{incident_id}", incident_id),
                )
            _add_event(
                connection, incident_id, "detected", SYSTEM_ACTOR,
                incident.get("description", "Incident detected."),
                {
                    "signals": [s.get("signal") for s in signals],
                    "technical_category": category,
                    "correlated_with": correlation_id,
                },
            )

        row = _fetch(connection, incident_id)

    return _row_to_incident(row)


def recover_incident(incident_id: int) -> None:
    """Mark an active incident as recovered."""
    now = utc_now()

    with transaction() as connection:
        cursor = connection.execute(
            """
            UPDATE incidents
            SET status = 'Recovered',
                recovered_at = ?,
                updated_at = ?
            WHERE id = ? AND status = 'Active'
            """,
            (now, now, incident_id),
        )
        if cursor.rowcount:
            _add_event(
                connection, incident_id, "recovered", SYSTEM_ACTOR,
                "Marked recovered.",
            )


def recover_stale_incidents(
    recovery_after_seconds: int = 30,
) -> int:
    """
    Recover active incidents whose last detected error is old enough.

    Only unacknowledged (``Active``) incidents are recovered automatically.
    Returns the number of incidents recovered.
    """
    if recovery_after_seconds < 1:
        raise ValueError("recovery_after_seconds must be at least 1")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=recovery_after_seconds)
    recovered_count = 0

    with transaction() as connection:
        active_incidents = connection.execute(
            """
            SELECT id, last_seen
            FROM incidents
            WHERE status = 'Active'
            """
        ).fetchall()

        for incident in active_incidents:
            try:
                last_seen = datetime.fromisoformat(
                    incident["last_seen"].replace("Z", "+00:00")
                )

                if last_seen.tzinfo is None:
                    last_seen = last_seen.replace(
                        tzinfo=timezone.utc
                    )

                if last_seen <= cutoff:
                    connection.execute(
                        """
                        UPDATE incidents
                        SET status = 'Recovered',
                            recovered_at = ?,
                            updated_at = ?
                        WHERE id = ? AND status = 'Active'
                        """,
                        (
                            now.isoformat(),
                            now.isoformat(),
                            incident["id"],
                        ),
                    )
                    _add_event(
                        connection, incident["id"], "recovered", SYSTEM_ACTOR,
                        f"No new errors for {recovery_after_seconds} seconds; "
                        "marked recovered automatically.",
                    )
                    recovered_count += 1

            except (ValueError, TypeError, AttributeError):
                # Keep the incident active if its timestamp is invalid.
                continue

    return recovered_count


# --------------------------------------------------------------------------
# Queries
# --------------------------------------------------------------------------


def list_incidents(limit: int = 50, status: str | None = None) -> list[dict]:
    """Return the most recent incidents, including their evidence."""
    query = "SELECT * FROM incidents"
    params: list = []
    if status is not None:
        if status not in ALL_STATUSES:
            raise ValueError(f"Unknown status: {status}")
        query += " WHERE status = ?"
        params.append(status)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with transaction() as connection:
        rows = connection.execute(query, params).fetchall()

    return [_row_to_incident(row) for row in rows]


def get_incident(incident_id: int) -> dict:
    """Return one incident or raise :class:`IncidentNotFoundError`."""
    with transaction() as connection:
        return _row_to_incident(_fetch(connection, incident_id))


def list_incident_events(incident_id: int) -> list[dict]:
    """Return the incident's timeline, oldest first."""
    with transaction() as connection:
        rows = connection.execute(
            """
            SELECT * FROM incident_events
            WHERE incident_id = ? ORDER BY id ASC
            """,
            (incident_id,),
        ).fetchall()
    events = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json") or "{}")
        events.append(item)
    return events


def list_correlated_incidents(correlation_id: str) -> list[dict]:
    """Return every incident sharing a correlation id, oldest first."""
    with transaction() as connection:
        rows = connection.execute(
            "SELECT * FROM incidents WHERE correlation_id = ? ORDER BY id ASC",
            (correlation_id,),
        ).fetchall()
    return [_row_to_incident(row) for row in rows]


# --------------------------------------------------------------------------
# Human-in-the-loop actions
# --------------------------------------------------------------------------


def change_status(
    incident_id: int,
    new_status: str,
    actor: str,
    note: str = "",
    resolution_summary: str | None = None,
) -> dict:
    """Move an incident to a new status after validating the transition."""
    actor = _require_actor(actor)
    if new_status not in ALL_STATUSES:
        raise ValueError(f"Unknown status: {new_status}")
    if new_status == STATUS_RECOVERED:
        raise InvalidTransitionError(
            "Recovered is set automatically; resolve the incident instead."
        )

    now = utc_now()
    with transaction() as connection:
        row = _fetch(connection, incident_id)
        current = row["status"]
        if new_status not in ALLOWED_TRANSITIONS.get(current, ()):
            raise InvalidTransitionError(
                f"Cannot move incident {incident_id} from {current} to {new_status}."
            )

        updates = {"status": new_status, "updated_at": now}

        if new_status == STATUS_ACKNOWLEDGED or (
            row["acknowledged_at"] is None and new_status in OPEN_STATUSES
        ):
            updates["acknowledged_at"] = row["acknowledged_at"] or now
            updates["acknowledged_by"] = row["acknowledged_by"] or actor

        if new_status == STATUS_RESOLVED:
            summary = (resolution_summary or "").strip()
            if not summary:
                raise ValueError("A resolution summary is required to resolve.")
            updates.update(
                resolved_at=now, resolved_by=actor, resolution_summary=summary
            )
            if row["acknowledged_at"] is None:
                updates["acknowledged_at"] = now
                updates["acknowledged_by"] = actor

        if current in CLOSED_STATUSES:
            # Reopened: clear closure fields but keep the timeline.
            updates.update(
                resolved_at=None, resolved_by=None, resolution_summary=None,
                recovered_at=None,
            )

        assignments = ", ".join(f"{column} = ?" for column in updates)
        connection.execute(
            f"UPDATE incidents SET {assignments} WHERE id = ?",
            (*updates.values(), incident_id),
        )
        event_type = (
            "reopened" if current in CLOSED_STATUSES else "status_changed"
        )
        _add_event(
            connection, incident_id, event_type, actor,
            note.strip() or f"{current} -> {new_status}",
            {"from": current, "to": new_status,
             "resolution_summary": updates.get("resolution_summary")},
        )
        row = _fetch(connection, incident_id)

    return _row_to_incident(row)


def acknowledge_incident(incident_id: int, actor: str, note: str = "") -> dict:
    return change_status(incident_id, STATUS_ACKNOWLEDGED, actor, note)


def resolve_incident(
    incident_id: int, actor: str, resolution_summary: str, note: str = ""
) -> dict:
    return change_status(
        incident_id, STATUS_RESOLVED, actor, note,
        resolution_summary=resolution_summary,
    )


def assign_incident(incident_id: int, assignee: str, actor: str) -> dict:
    """Assign an incident owner."""
    actor = _require_actor(actor)
    assignee = _require_actor(assignee)
    with transaction() as connection:
        _fetch(connection, incident_id)
        connection.execute(
            "UPDATE incidents SET assigned_to = ?, updated_at = ? WHERE id = ?",
            (assignee, utc_now(), incident_id),
        )
        _add_event(
            connection, incident_id, "assigned", actor,
            f"Assigned to {assignee}.", {"assignee": assignee},
        )
        row = _fetch(connection, incident_id)
    return _row_to_incident(row)


def add_incident_note(incident_id: int, actor: str, note: str) -> None:
    """Append an engineer note to the incident timeline."""
    actor = _require_actor(actor)
    note = (note or "").strip()
    if not note:
        raise ValueError("Note cannot be empty.")
    with transaction() as connection:
        _fetch(connection, incident_id)
        _add_event(connection, incident_id, "note", actor, note)


def record_incident_event(
    incident_id: int,
    event_type: str,
    actor: str,
    message: str = "",
    details: dict | None = None,
) -> None:
    """Append an arbitrary audit event (used by other modules)."""
    actor = _require_actor(actor)
    with transaction() as connection:
        _fetch(connection, incident_id)
        _add_event(connection, incident_id, event_type, actor, message, details)


initialize_database()
