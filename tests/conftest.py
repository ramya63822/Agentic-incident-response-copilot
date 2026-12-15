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


DEPLOYMENT_ENV_VARS = (
    "IRC_API_TOKEN",
    "IRC_PAYMENTS_REQUIRE_TOKEN",
    "IRC_PAYMENT_LOG_URL",
    "IRC_ALLOW_INSECURE_LOG_URL",
    "IRC_OPERATOR_PASSWORD",
    "IRC_REQUIRE_OPERATOR_AUTH",
    "IRC_LOGS_MAX_LINES",
    "IRC_LOGS_MAX_BYTES",
    "IRC_PAYMENT_LOG_MAX_BYTES",
    "IRC_PAYMENT_LOG_TIMEOUT_SECONDS",
    "IRC_AUTO_INIT_KNOWLEDGE_BASE",
    "IRC_LOG_DIR",
    "IRC_LOG_ROTATE_BYTES",
    "IRC_LOG_BACKUP_COUNT",
    "IRC_MONITOR_MAX_LOG_LINES",
    "IRC_MONITOR_MAX_LOG_BYTES",
    "IRC_DASHBOARD_ACCESS",
    "IRC_VIEWER_PASSWORD",
)


@pytest.fixture(autouse=True)
def _local_development_env(monkeypatch):
    """Start every test in local-development mode, whatever the developer's
    .env contains (python-dotenv loads it into os.environ at import)."""
    for name in DEPLOYMENT_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Point all persistence at a fresh temporary SQLite database."""
    path = tmp_path / "test_incidents.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    db.run_migrations()
    return path
