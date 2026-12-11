"""Headless tests for the Streamlit analytics page."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

from incident_copilot import db

PAGE = str(Path(__file__).resolve().parent.parent / "pages" / "2_Analytics.py")


def add(status, category, created, resolved=None, severity="High"):
    with db.transaction() as connection:
        connection.execute(
            """
            INSERT INTO incidents (service, title, severity, status, error_count,
                first_seen, last_seen, evidence_json, created_at, updated_at,
                fingerprint, technical_category, correlation_id, resolved_at)
            VALUES ('payment-api', 't', ?, ?, 3, ?, ?, '[]', ?, ?, ?, ?, 'COR-X', ?)
            """,
            (severity, status, created, created, created, created,
             f"payment-api|{category}", category, resolved),
        )


def metrics(page) -> dict:
    return {m.label: m.value for m in page.metric}


def test_empty_database_shows_guidance(isolated_db):
    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()

    assert not page.exception
    assert any("No incidents have been recorded yet" in i.value for i in page.info)
    assert not page.metric


def test_dashboard_renders_metrics_charts_and_na(isolated_db):
    add("Active", "database_failure", "2026-11-02T09:00:30+00:00")
    add("Recovered", "rate_limiting", "2026-11-03T09:00:00+00:00", severity="Medium")

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()

    assert not page.exception
    values = metrics(page)
    assert values["Total incidents"] == "2"
    assert values["Active"] == "1"
    assert values["Closed"] == "1"
    assert values["MTTR"] == "N/A"          # nothing resolved
    assert values["MTTD"] == "0s"           # first_seen == created_at here
    text = " ".join(m.value for m in page.markdown)
    assert "By technical category" in text
    # Shared correlation id -> one correlated group of two incidents.
    assert values["Correlated groups"] == "1"
    assert any("No remediation" in i.value for i in page.info)


def test_status_filter_updates_results(isolated_db):
    add("Active", "database_failure", "2026-11-02T09:00:00+00:00")
    add("Resolved", "database_failure", "2026-11-02T10:00:00+00:00",
        resolved="2026-11-02T11:00:00+00:00")

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()
    page.multiselect(key="analytics_statuses").select("Resolved").run()

    assert not page.exception
    values = metrics(page)
    assert values["Total incidents"] == "1"
    assert values["Resolved"] == "1"
    assert values["MTTR"] == "1h 0m"


def test_filters_with_no_matches(isolated_db):
    add("Active", "database_failure", "2026-11-02T09:00:00+00:00", severity="High")
    add("Active", "rate_limiting", "2026-11-02T09:00:00+00:00", severity="Low")

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()
    page.multiselect(key="analytics_categories").select("rate_limiting").run()
    page.multiselect(key="analytics_severities").select("High").run()

    assert not page.exception
    assert metrics(page)["Total incidents"] == "0"
    assert any("No incidents match these filters" in i.value for i in page.info)
