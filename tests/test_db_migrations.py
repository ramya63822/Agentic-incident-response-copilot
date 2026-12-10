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


def test_migrations_are_idempotent(isolated_db):
    assert db.run_migrations() == []
    assert db.current_schema_version() == max(v for v, _, _ in db.MIGRATIONS)
