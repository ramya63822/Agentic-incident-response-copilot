"""Display of recommended diagnostic checks (strings, objects, odd values).

Regression: checks returned by the LLM as objects were shown as raw Python
text such as ``{'statement': ..., 'evidence_ids': ['RB-1']}``.
"""

import copy

import pytest
from streamlit.testing.v1 import AppTest

from report_view import format_check

HEADING = "### Recommended Diagnostic Checks"


def make_report(checks) -> dict:
    return {
        "incident_summary": "Database timeouts.",
        "recommended_checks": checks,
        "evidence_sources": {
            "runbooks": [
                {"citation_id": "RB-1", "source": "payment_service.md", "excerpt": "x"}
            ],
        },
    }


def _app(report):
    import streamlit as st

    from report_view import render_investigation_report

    render_investigation_report(report)
    st.session_state["report_after"] = report


def render(report):
    app = AppTest.from_function(_app, kwargs={"report": report}, default_timeout=60)
    app.run()
    assert not app.exception
    return app


def shown_checks(app) -> list[str]:
    """Bullets between the checks heading and the next heading."""
    values = [item.value for item in app.markdown]
    following = values[values.index(HEADING) + 1:]
    end = next(i for i, value in enumerate(following) if value.startswith("### "))
    return [line for value in following[:end] for line in value.split("\n")]


def test_string_check_is_unchanged():
    assert format_check("Check the pool [RB-1]") == "Check the pool [RB-1]"


@pytest.mark.parametrize("key", ["check", "statement"])
def test_observed_object_formats_are_readable(key):
    """The two shapes returned by the live model during the demo."""
    check = {key: "Verify database health.", "evidence_ids": ["RB-1"]}
    assert format_check(check) == "Verify database health. [RB-1]"


def test_extra_fields_are_kept_as_labelled_text():
    check = {
        "check": "Check the pool", "priority": "high",
        "expected_result": None, "commands_needed": False, "owners": ["dba", "sre"],
    }
    assert format_check(check) == (
        "Check the pool (Priority: high; Commands needed: no; Owners: dba, sre)"
    )


def test_object_without_known_text_field():
    assert format_check({"target": "payment-db", "metric": {"pool_size": 5}}) == (
        "Target: payment-db; Metric: Pool size: 5"
    )


def test_citations_are_not_duplicated_and_unknown_ids_are_marked():
    assert format_check(
        {"check": "Check the pool [RB-1]", "evidence_ids": ["RB-1", "HI-1", "HI-1"]}
    ) == "Check the pool [RB-1] [HI-1]"
    assert format_check(
        {"check": "Check the pool", "evidence_ids": "RB-1, RB-9"}, known_ids={"RB-1"}
    ) == "Check the pool [RB-1, RB-9 (not found in evidence sources)]"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""), ("", ""), ("  \n ", ""), ({}, ""), ([], ""),
        ({"check": None}, ""), ({"check": "  ", "evidence_ids": ["RB-1"]}, ""),
        (42, "42"), (True, "yes"),
        (["Check A", {"check": "B"}], "Check A, Check: B"),
        ("Line one\nline two", "Line one line two"),
        ({"check": {"name": "Pool"}}, "Check: Name: Pool"),
        ({"check": "Check", "evidence_ids": [None, 7]}, "Check [7]"),
    ],
)
def test_unexpected_values_do_not_fail(value, expected):
    assert format_check(value) == expected


def test_report_shows_mixed_checks_as_clean_text_without_changing_data():
    checks = [
        "Check recent deployments",
        {"statement": "Verify pool usage", "evidence_ids": ["RB-1"]},
        {"check": "Check dependencies", "evidence_ids": ["RB-9"]},
        None, {}, 3,
    ]
    report = make_report(checks)
    original = copy.deepcopy(report)
    app = render(report)

    assert shown_checks(app) == [
        "- Check recent deployments",
        "- Verify pool usage [RB-1]",
        "- Check dependencies [RB-9 (not found in evidence sources)]",
        "- 3",
    ]
    assert report == original
    assert app.session_state["report_after"] == original


@pytest.mark.parametrize("checks", [None, [], "", [None, {}]])
def test_report_without_checks_says_so(checks):
    app = render(make_report(checks))
    assert shown_checks(app) == []
    assert "No diagnostic checks were recommended." in [i.value for i in app.info]


@pytest.mark.parametrize(
    ("checks", "expected"),
    [("Check the pool", "- Check the pool"), ({"check": "Check the pool"}, "- Check the pool")],
)
def test_single_check_not_wrapped_in_a_list(checks, expected):
    assert shown_checks(render(make_report(checks))) == [expected]
