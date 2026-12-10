"""Shared fixtures."""

import os
import tempfile
from pathlib import Path

# Keep the whole test session away from the live data/incidents.db.
# incident_store runs migrations when first imported and incident_copilot.db
# reads IRC_DB_PATH at import time, so this must be set before any project
# module is imported.
os.environ["IRC_DB_PATH"] = str(
    Path(tempfile.mkdtemp(prefix="irc-tests-")) / "session.db"
)

import pytest  # noqa: E402

from incident_copilot import db  # noqa: E402


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Point all persistence at a fresh temporary SQLite database."""
    path = tmp_path / "test_incidents.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    db.run_migrations()
    return path
