"""SQLite connection handling and versioned schema migrations.

Migrations are applied in order and recorded in ``schema_migrations``.
Each migration is idempotent (columns are added only when missing) so an
existing ``data/incidents.db`` created by earlier versions is upgraded in
place without data loss. Migrations never drop or rewrite user data.

The database path defaults to ``data/incidents.db`` and can be overridden
with the ``IRC_DB_PATH`` environment variable (used by Docker and tests).
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("IRC_DB_PATH", BASE_DIR / "data" / "incidents.db"))


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def get_connection() -> sqlite3.Connection:
    """Open a connection to the configured database.

    ``DB_PATH`` is read at call time so tests can redirect it.
    """
    path = Path(DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Yield a connection that commits on success and is always closed."""
    connection = get_connection()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table})")
    }


def _add_column(
    connection: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    if column not in _columns(connection, table):
        connection.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


# --------------------------------------------------------------------------
# Migrations
# --------------------------------------------------------------------------


def _migration_1_base_schema(connection: sqlite3.Connection) -> None:
    """Original prototype table (unchanged)."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service TEXT NOT NULL,
            title TEXT NOT NULL,
            severity TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Active',
            error_count INTEGER NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            recovered_at TEXT
        )
        """
    )


def _migration_2_lifecycle_and_correlation(
    connection: sqlite3.Connection,
) -> None:
    """Deduplication, correlation, human review and the event timeline."""
    for column, definition in (
        ("fingerprint", "TEXT"),
        ("technical_category", "TEXT NOT NULL DEFAULT 'unknown'"),
        ("signals_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("occurrence_count", "INTEGER NOT NULL DEFAULT 1"),
        ("correlation_id", "TEXT"),
        ("assigned_to", "TEXT"),
        ("acknowledged_at", "TEXT"),
        ("acknowledged_by", "TEXT"),
        ("resolved_at", "TEXT"),
        ("resolved_by", "TEXT"),
        ("resolution_summary", "TEXT"),
    ):
        _add_column(connection, "incidents", column, definition)

    # Backfill legacy rows so lookups by fingerprint/correlation work.
    connection.execute(
        """
        UPDATE incidents
        SET fingerprint = service || '|' || technical_category
        WHERE fingerprint IS NULL
        """
    )
    connection.execute(
        """
        UPDATE incidents
        SET correlation_id = 'COR-' || id
        WHERE correlation_id IS NULL
        """
    )

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS incident_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL
                REFERENCES incidents(id) ON DELETE CASCADE,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_incidents_fingerprint_status "
        "ON incidents(fingerprint, status)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_incident_events_incident "
        "ON incident_events(incident_id)"
    )


def _migration_3_simulated_remediation(connection: sqlite3.Connection) -> None:
    """Approval-gated simulated remediation and its verification history.

    Additive only: new tables and indexes; existing rows are untouched.
    """
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS remediation_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL
                REFERENCES incidents(id) ON DELETE CASCADE,
            action_id TEXT NOT NULL,
            target TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            status TEXT NOT NULL,
            recommendation_json TEXT NOT NULL DEFAULT '{}',
            decided_by TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            decision_note TEXT NOT NULL DEFAULT '',
            executed_by TEXT,
            executed_at TEXT,
            execution_result_json TEXT,
            verification_status TEXT,
            verified_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS remediation_verifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            remediation_id INTEGER NOT NULL
                REFERENCES remediation_actions(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            checked_by TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS simulated_components (
            name TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            restart_count INTEGER NOT NULL DEFAULT 0,
            last_action TEXT,
            last_action_at TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_remediation_actions_incident "
        "ON remediation_actions(incident_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_remediation_verifications_remediation "
        "ON remediation_verifications(remediation_id)"
    )


MIGRATIONS: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "base incidents table", _migration_1_base_schema),
    (2, "lifecycle, deduplication and correlation", _migration_2_lifecycle_and_correlation),
    (3, "simulated remediation, approvals and verification", _migration_3_simulated_remediation),
)


def applied_versions(connection: sqlite3.Connection) -> set[int]:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    return {
        row["version"]
        for row in connection.execute("SELECT version FROM schema_migrations")
    }


def run_migrations() -> list[int]:
    """Apply pending migrations; return the versions applied now."""
    applied_now: list[int] = []
    with transaction() as connection:
        done = applied_versions(connection)
        for version, description, migrate in MIGRATIONS:
            if version in done:
                continue
            migrate(connection)
            connection.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) "
                "VALUES (?, ?, ?)",
                (version, description, utc_now()),
            )
            applied_now.append(version)
    return applied_now


def current_schema_version() -> int:
    with transaction() as connection:
        versions = applied_versions(connection)
    return max(versions, default=0)
