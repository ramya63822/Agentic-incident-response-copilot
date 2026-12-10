import json
import sqlite3

from incident_copilot import db

LEGACY_SCHEMA = """
CREATE TABLE incidents (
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


def test_legacy_database_is_upgraded_without_data_loss(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.execute(LEGACY_SCHEMA)
    connection.execute(
        "INSERT INTO incidents (service, title, severity, status, error_count,"
        " first_seen, last_seen, evidence_json, created_at, updated_at)"
        " VALUES ('payment-api', 'Old', 'High', 'Recovered', 3, 't1', 't2',"
        " ?, 't1', 't2')",
        (json.dumps(["line"]),),
    )
    connection.commit()
    connection.close()

    monkeypatch.setattr(db, "DB_PATH", path)

    applied = db.run_migrations()

    assert applied == [version for version, _, _ in db.MIGRATIONS]
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM incidents").fetchone()
    assert row["title"] == "Old"
    assert json.loads(row["evidence_json"]) == ["line"]
    assert row["fingerprint"] == "payment-api|unknown"
    assert row["correlation_id"] == "COR-1"
    assert row["occurrence_count"] == 1


def test_remediation_migration_preserves_existing_incidents(tmp_path, monkeypatch):
    path = tmp_path / "v2.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    # Build a database at schema version 2 with existing data.
    with db.transaction() as conn:
        db.applied_versions(conn)
        for version, description, migrate in db.MIGRATIONS[:2]:
            migrate(conn)
            conn.execute(
                "INSERT INTO schema_migrations VALUES (?, ?, 't')",
                (version, description),
            )
        conn.execute(
            "INSERT INTO incidents (service, title, severity, status, error_count,"
            " first_seen, last_seen, evidence_json, created_at, updated_at)"
            " VALUES ('payment-api', 'Kept', 'High', 'Acknowledged', 3, 't1',"
            " 't2', '[\"line\"]', 't1', 't2')"
        )
        conn.execute(
            "INSERT INTO incident_events (incident_id, event_type, actor,"
            " created_at) VALUES (1, 'note', 'alice', 't3')"
        )

    assert db.run_migrations() == [3]

    with db.transaction() as conn:
        incident = conn.execute("SELECT * FROM incidents").fetchone()
        events = conn.execute("SELECT COUNT(*) FROM incident_events").fetchone()[0]
        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert (incident["title"], incident["status"]) == ("Kept", "Acknowledged")
    assert events == 1
    assert {"remediation_actions", "remediation_verifications",
            "simulated_components"} <= tables


def test_migrations_are_idempotent(isolated_db):
    assert db.run_migrations() == []
    assert db.current_schema_version() == max(v for v, _, _ in db.MIGRATIONS)
