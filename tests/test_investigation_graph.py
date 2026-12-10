
import pytest
from incident_copilot.investigation_graph import verify_node
from incident_copilot import investigation_graph as graph_module


def test_classify_simulated_incident():
    result = graph_module.classify_node({
        "current_logs": [
            "ERROR status=500 reason=simulated_failure"
        ]
    })

    assert result["classification"]["classification"] == "simulated"
    assert result["failure_injection_detected"] is True


def test_classify_operational_candidate():
    result = graph_module.classify_node({
        "current_logs": [
            "ERROR database connection timeout"
        ]
    })

    assert (
        result["classification"]["classification"]
        == "operational_candidate"
    )


def test_classify_mixed_incident():
    result = graph_module.classify_node({
        "current_logs": [
            "ERROR reason=simulated_failure",
            "ERROR database connection timeout",
        ]
    })

    assert result["classification"]["classification"] == "mixed"


def test_verify_rejects_missing_fields():
    with pytest.raises(RuntimeError, match="Missing report fields"):
        graph_module.verify_node({
            "report": {},
            "classification": {"classification": "unknown"},
            "failure_injection_detected": False,
            "current_logs": [],
            "retrieved_evidence": {
                "runbooks": [],
                "historical_incidents": [],
            },
        })


def test_verify_rejects_invalid_root_cause_type():
    report = {
        "incident_summary": "Test incident",
        "observed_facts": [],
        "possible_causes": [],
        "recommended_checks": [],
        "root_cause_confirmed": "false",
        "limitations": [],
    }

    with pytest.raises(
        RuntimeError,
        match="root_cause_confirmed must be a boolean",
    ):
        graph_module.verify_node({
            "report": report,
            "classification": {"classification": "simulated"},
            "failure_injection_detected": True,
            "current_logs": [],
            "retrieved_evidence": {
                "runbooks": [],
                "historical_incidents": [],
            },
        })


def test_verify_normalizes_string_limitations():
    report = {
        "incident_summary": "Simulated payment failure",
        "observed_facts": [],
        "possible_causes": [],
        "recommended_checks": [],
        "root_cause_confirmed": False,
        "limitations": "No production metrics available.",
    }

    result = graph_module.verify_node({
        "report": report,
        "classification": {"classification": "simulated"},
        "failure_injection_detected": True,
        "current_logs": ["reason=simulated_failure"],
        "retrieved_evidence": {
            "runbooks": [],
            "historical_incidents": [],
        },
    })

    assert result["report"]["limitations"] == [
        "No production metrics available."
    ]


def test_verify_downgrades_root_cause_based_on_historical_context():
    report = {
        "incident_summary": "Payment failure",
        "observed_facts": [],
        "possible_causes": [],
        "recommended_checks": [],
        "root_cause_confirmed": True,
        "limitations": [],
    }

    state = {
        "report": report,
        "retrieved_evidence": {
            "historical_incidents": [
                {"id": "INC-SAMPLE-001"}
            ],
            "runbooks": [],
        },
        "classification": {},
        "failure_injection_detected": False,
        "current_logs": [],
    }

    result = verify_node(state)
    verified_report = result["report"]

    assert verified_report["root_cause_confirmed"] is False

    assert any(
        "Root cause confirmation was withheld"
        in limitation
        for limitation in verified_report["limitations"]
    )


def test_classify_adds_technical_classification():
    result = graph_module.classify_node({
        "current_logs": [
            "ERROR payment-api database connection timeout status=500"
        ]
    })

    assert (
        result["technical_classification"]["category"]
        == "database_failure"
    )


def _verified(technical):
    return verify_node({
        "report": {
            "incident_summary": "s",
            "observed_facts": [],
            "possible_causes": [],
            "recommended_checks": [],
            "root_cause_confirmed": False,
            "limitations": [],
        },
        "retrieved_evidence": {"runbooks": [], "historical_incidents": []},
        "classification": {"classification": "simulated"},
        "technical_classification": technical,
        "failure_injection_detected": True,
        "current_logs": ["x"],
    })["report"]


def test_verify_attaches_technical_classification_deterministically():
    technical = {"category": "database_failure", "confidence": "high",
                 "ambiguous": False}

    report = _verified(technical)

    assert report["technical_classification"] == technical
    assert report["limitations"] == []


def test_verify_flags_unknown_or_low_confidence_category():
    unknown = _verified({"category": "unknown", "confidence": "none"})
    low = _verified({"category": "payment_failure", "confidence": "low",
                     "ambiguous": True})

    assert any("manual triage" in item for item in unknown["limitations"])
    assert any("low confidence" in item for item in low["limitations"])


def test_retrieval_query_includes_category_hint(monkeypatch):
    captured = {}

    def fake_retrieve(query, top_k=3):
        captured["query"] = query
        return {"query": query, "runbooks": [], "historical_incidents": []}

    monkeypatch.setattr(graph_module, "retrieve_evidence", fake_retrieve)

    graph_module.retrieve_node({
        "incident": {"title": "t"},
        "current_logs": ["ERROR deadlock detected"],
        "technical_classification": {"category": "database_failure"},
    })

    assert "database failure" in captured["query"]
