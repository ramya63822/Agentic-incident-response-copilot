"""Root-cause banner and evidence explorer built from a stored report."""

import copy

import pytest
from streamlit.testing.v1 import AppTest

import ui_theme


def make_report(**changes) -> dict:
    report = {
        "incident_summary": "Database timeouts.",
        "observed_facts": [
            {"statement": "Two timeouts.", "evidence_ids": ["LOG-1", "LOG-2"],
             "grounding": "current_logs"},
        ],
        "unsupported_claims": [
            {"statement": "A deploy happened.", "invalid_evidence_ids": ["LOG-7"],
             "reason": "Cited evidence ids do not exist."},
        ],
        "possible_causes": [
            {"hypothesis": "Pool exhaustion", "confidence": "High",
             "grounding": "log_supported", "evidence_ids": ["LOG-1", "RB-1"]},
            {"hypothesis": "Bad release", "confidence": "Low", "model_confidence": "High",
             "grounding": "context_only", "evidence_ids": ["HI-1"],
             "supporting_evidence": [{"note": "seen before"}]},
        ],
        "recommended_checks": ["Check the pool [RB-1]"],
        "root_cause_confirmed": False,
        "evidence_sources": {
            "current_logs": [
                {"citation_id": "LOG-1", "line": "ERROR first"},
                {"citation_id": "LOG-2", "line": "ERROR second"},
            ],
            "runbooks": [
                {"citation_id": "RB-1", "source": "payment_service.md",
                 "excerpt": "Check saturation.", "relevance_score": 0.81},
                {"citation_id": "RB-2", "source": "other.md", "excerpt": "Unused."},
            ],
            "historical_incidents": [
                {"citation_id": "HI-1", "source": "historical_incidents.json",
                 "excerpt": "Old outage."},
            ],
        },
    }
    report.update(changes)
    return report


def _explorer(report):
    from report_view import render_evidence_explorer

    render_evidence_explorer(report)


def _report(report):
    from report_view import render_investigation_report

    render_investigation_report(report)


def run(function, report):
    app = AppTest.from_function(function, kwargs={"report": report}, default_timeout=60)
    app.run()
    assert not app.exception
    return app


def test_each_source_is_listed_once_with_its_claims():
    report = make_report()
    original = copy.deepcopy(report)
    app = run(_explorer, report)

    assert [c.value for c in app.code] == [
        "ERROR first", "ERROR second", "Check saturation.", "Unused.", "Old outage.",
    ]
    cited = [c.value for c in app.caption if c.value.startswith(("Cited by", "Retrieved but"))]
    assert cited == [
        "Cited by: Fact 1, Hypothesis 1",
        "Cited by: Fact 1",
        "Cited by: Hypothesis 1, Check 1",
        "Retrieved but not cited by any claim.",
        "Cited by: Hypothesis 2",
    ]
    assert report == original


def test_validation_counts_and_unknown_citations():
    app = run(_explorer, make_report())
    assert {m.label: m.value for m in app.metric} == {
        "Facts with evidence": "1",
        "Hypotheses backed by logs": "1 of 2",
        "Claims excluded": "1",
        "Unknown citations": "1",
    }
    assert any("`LOG-7`" in w.value for w in app.warning)


def test_source_filter():
    app = run(_explorer, make_report())
    app.segmented_control[0].set_value("runbooks").run()
    assert [c.value for c in app.code] == ["Check saturation.", "Unused."]


def test_historical_incidents_are_marked_as_context():
    app = run(_explorer, make_report())
    assert any("never proof of the current cause" in c.value for c in app.caption)


def test_empty_report_does_not_invent_evidence():
    app = run(_explorer, {"incident_summary": "x"})
    assert not app.code
    assert [m.value for m in app.metric] == ["0", "0 of 0", "0", "0"]


@pytest.mark.parametrize("view", [_report, _explorer])
def test_unconfirmed_root_cause_is_always_visible(view):
    app = run(view, make_report())
    assert any("Root cause is not confirmed" in w.value for w in app.warning)


def test_root_cause_banner_comes_before_hypotheses():
    values = [m.value for m in run(_report, make_report()).markdown]
    assert values.index("### Root Cause Assessment") < values.index(
        "### AI-Generated Hypotheses"
    )


def test_context_only_hypothesis_is_flagged_and_objects_are_readable():
    app = run(_report, make_report())
    assert any("Runbook/historical context only" in w.value for w in app.warning)
    text = " ".join(m.value for m in app.markdown)
    assert "model said: High" in text
    assert "Note: seen before" in text and "{'note'" not in text


def test_model_text_cannot_load_images_or_html():
    attack = "Cause ![x](http://attacker.example/p.png) <script>alert(1)</script>"
    report = make_report(
        incident_summary=attack, recommended_checks=[attack], limitations=[attack],
        possible_causes=[{"hypothesis": attack, "confidence": "Low",
                          "supporting_evidence": [attack]}],
    )
    app = run(_report, report)
    attacked = [m for m in app.markdown if "attacker" in m.value]
    assert len(attacked) >= 5
    assert all("![" not in m.value and not m.allow_html for m in attacked)
    assert not app.get("html")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("plain text", "plain text"),
        ("a\n# b", "a \\# b"),
        ("[x](y) `z`", "\\[x\\]\\(y\\) \\`z\\`"),
        (":red-badge[x]", "\\:red-badge\\[x\\]"),
        (None, "None"),
    ],
)
def test_escape_shows_markdown_literally(value, expected):
    assert ui_theme.escape(value) == expected


def test_mono_cannot_be_broken_out_of():
    assert ui_theme.mono("a` ![x](y) `b") == "`a' ![x](y) 'b`"
    assert ui_theme.mono("") == "`n/a`"


def test_static_folder_holds_only_fonts_and_licences():
    """Static files are served without sign-in."""
    from pathlib import Path

    static = Path(ui_theme.__file__).parent / "static"
    files = [f for f in static.rglob("*") if f.is_file()]
    assert files
    assert all(f.suffix == ".woff2" or f.name.endswith("-LICENSE.txt") for f in files)
