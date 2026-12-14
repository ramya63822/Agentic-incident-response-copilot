"""Headless tests for the Streamlit analytics page."""

import json
from pathlib import Path

import pytest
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


def trend_charts(page) -> list[dict]:
    """Vega-Lite specs of the two trend charts (detected/closed, severity)."""
    specs = [json.loads(chart.proto.spec) for chart in page.get("vega_lite_chart")]
    charts = [s for s in specs if s["encoding"]["x"].get("field") == "label"]
    assert len(charts) == 2, "both trend charts should be on the page"
    return charts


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


def test_default_view_plots_closure_after_latest_detection(isolated_db):
    add("Resolved", "database_failure", "2026-11-02T09:00:00+00:00",
        resolved="2026-11-05T09:00:00+00:00")
    add("Resolved", "rate_limiting", "2026-11-02T10:00:00+00:00")  # no closing date

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()

    assert not page.exception
    [trend] = [d.value for d in page.dataframe if "period" in d.value.columns]
    assert list(trend["period"]) == ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    assert list(trend["closed"]) == [0, 0, 0, 1]
    assert metrics(page)["Closed"] == "2"
    assert metrics(page)["MTTR"] == "3d 0h"
    assert any("1 closed incident(s) not plotted" in c.value for c in page.caption)


@pytest.mark.parametrize("created", [
    "2026-11-02T00:05:00+00:00",   # still 1 November in the Americas
    "2026-11-02T23:55:00+00:00",   # already 3 November in Asia
    "2026-11-03T04:00:00+05:30",   # stored with an offset: 2 November in UTC
])
def test_trend_dates_are_fixed_text_not_browser_dates(isolated_db, created):
    add("Active", "database_failure", created)

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()

    assert not page.exception
    for spec in trend_charts(page):
        x = spec["encoding"]["x"]
        # An ordered axis of ready-made text leaves the browser nothing to shift
        # into its own time zone, and nothing to label with hours.
        assert x["type"] == "ordinal"
        assert x["scale"]["domain"] == ["2 Nov 2026"]
        assert "timeUnit" not in json.dumps(spec)
        assert '"temporal"' not in json.dumps(spec)
        assert spec["encoding"]["tooltip"][0]["field"] == "label"


def test_trend_charts_share_every_day_in_calendar_order(isolated_db):
    add("Resolved", "database_failure", "2026-10-30T12:00:00+00:00",
        resolved="2026-11-02T12:00:00+00:00")

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()

    # Not alphabetical, and the severity chart keeps days without detections.
    for spec in trend_charts(page):
        assert spec["encoding"]["x"]["scale"]["domain"] == [
            "30 Oct 2026", "31 Oct 2026", "1 Nov 2026", "2 Nov 2026"]
        assert spec["encoding"]["x"]["sort"] is None


def test_weekly_trend_labels_the_week_start(isolated_db):
    add("Active", "database_failure", "2026-11-04T12:00:00+00:00")  # a Wednesday

    page = AppTest.from_file(PAGE, default_timeout=60)
    page.run()
    page.radio(key="analytics_granularity").set_value("Week").run()

    for spec in trend_charts(page):
        assert spec["encoding"]["x"]["scale"]["domain"] == ["2 Nov 2026"]
        assert spec["encoding"]["tooltip"][0]["title"] == "Week starting"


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
