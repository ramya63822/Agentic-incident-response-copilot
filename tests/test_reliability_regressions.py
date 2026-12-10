"""Regression tests for the four Phase 6 evaluation findings.

The log lines here are deliberately *new* phrasings, not copies of the
evaluation scenarios, so they test the mechanism of each fix rather than
the specific cases that exposed the problem.
"""

import pytest

from incident_copilot import evidence_retriever as er
from incident_copilot import grounding
from incident_copilot.technical_classifier import classify_technical

T = "2026-12-01T08:00:00Z"


def log(message: str, level: str = "ERROR") -> str:
    return f"{T} {level} checkout-api {message}"


# ----------------------------------------- 1. mixed-evidence misclassification


def test_generic_route_symptom_cannot_outvote_real_causes():
    lines = (
        [log("deadlock detected on orders table status=500 route=/charge")] * 3
        + [log("downstream tax-service timed out status=504 route=/charge")] * 2
    )

    result = classify_technical(lines)

    assert result["category"] == "database_failure"
    payment = next(c for c in result["categories"] if c["category"] == "payment_failure")
    # Still listed (transparency) but explained away by the specific causes.
    assert payment["explained_away"] is True
    assert payment["score"] == 0
    assert payment["raw_score"] > 0


def test_generic_symptoms_still_count_when_nothing_specific_matches():
    result = classify_technical([log("request failed status=500 route=/charge")] * 3)

    assert result["category"] == "payment_failure"
    assert result["confidence"] == "low"


def test_specific_evidence_is_unaffected_by_explaining_away():
    result = classify_technical([log("card declined by issuer status=402 route=/charge")] * 3)

    assert result["category"] == "payment_failure"
    assert result["confidence"] == "high"
    assert result["ambiguous"] is False


# ----------------------------------------------- 2. weak ambiguity detection


def test_second_failure_mode_on_separate_lines_is_ambiguous():
    lines = (
        [log("too many requests from tenant t-1 status=429")] * 4
        + [log("invalid api key for tenant t-1 status=401")] * 2
    )

    result = classify_technical(lines)

    assert result["category"] == "rate_limiting"
    assert result["ambiguous"] is True
    assert "authentication_failure" in result["ambiguous_with"]
    assert any("second failure mode" in r for r in result["ambiguity_reasons"])
    assert result["confidence"] == "low"


def test_a_stray_line_does_not_make_evidence_ambiguous():
    lines = (
        [log("sqlstate 40001 serialization failure status=500")] * 12
        + [log("too many requests status=429")] * 2
    )

    result = classify_technical(lines)

    assert result["category"] == "database_failure"
    assert result["ambiguous"] is False  # 2 < 25% of 12 lines


def test_lines_describing_two_mechanisms_are_ambiguous():
    result = classify_technical([log("postgres connection pool exhausted (64/64)")] * 3)

    assert result["category"] == "resource_exhaustion"
    assert result["ambiguous"] is True
    assert result["ambiguous_with"] == ["database_failure"]


def test_status_code_without_mechanism_is_ambiguous():
    result = classify_technical([log("request failed status=502 route=/orders")] * 3)

    assert result["category"] == "dependency_timeout"
    assert result["ambiguous"] is True
    assert any("no failure mechanism" in r for r in result["ambiguity_reasons"])


def test_overlapping_status_codes_alone_do_not_create_ambiguity():
    # The mechanism (refused connection) is described; the 502 is only the response.
    result = classify_technical([log("connection refused by inventory:9000 status=502")] * 3)

    assert result["category"] == "network_failure"
    assert result["ambiguous"] is False


def test_unknown_result_has_ambiguity_fields():
    result = classify_technical([log("cache warmed")])

    assert result["ambiguous_with"] == [] and result["ambiguity_reasons"] == []


# --------------------------------- 3. retrieval for unknown-category incidents


def _item(source, type_, distance, **metadata):
    return {"content": source, "source": source, "type": type_, "distance": distance,
            "metadata": {"source": source, "type": type_, "chunk_index": 0, **metadata}}


@pytest.fixture
def searched(monkeypatch):
    calls = []

    def search(query, top_k=3, max_distance=0.75, source_type=None, **kwargs):
        calls.append(source_type)
        if source_type == "runbook":
            return [_item("general.md", "runbook", 0.4)]
        return [_item("historical_incidents.json", "historical_incident", 0.3,
                      incident_id="INC-9")]

    monkeypatch.setattr(er, "search_knowledge", search)
    return calls


def test_unknown_category_excludes_historical_incidents(searched):
    result = er.retrieve_evidence("odd errors", category="unknown")

    assert searched == ["runbook"]
    assert result["historical_incidents"] == []
    assert result["category_unknown"] is True
    assert result["excluded_source_types"] == ["historical_incident"]
    assert result["runbooks"][0]["general_guidance"] is True


def test_missing_category_keeps_plain_search(searched):
    result = er.retrieve_evidence("odd errors")

    assert searched == ["runbook", "historical_incident"]
    assert result["category_unknown"] is False
    assert result["historical_incidents"][0]["incident_id"] == "INC-9"
    assert result["runbooks"][0]["general_guidance"] is False


def test_report_explains_unknown_category_retrieval():
    from incident_copilot import investigation_graph as graph

    logs = [log("ledger checksum drift detected batch=7")] * 3
    state = {"incident": {"title": "t"}, "current_logs": logs,
             "retrieved_evidence": {"runbooks": [], "historical_incidents": [],
                                    "category_unknown": True}}
    state.update(graph.classify_node(state))
    state["report"] = {"incident_summary": "s", "observed_facts": [],
                       "possible_causes": [], "recommended_checks": [],
                       "root_cause_confirmed": False, "limitations": []}

    report = graph.verify_node(state)["report"]

    assert any("historical incidents were not retrieved" in note
               for note in report["system_limitations"])


# ------------------- 4. root-cause confirmation despite valid log citations


def _hypothesis(text, grounding_label="log_supported", confidence="High"):
    return {"hypothesis": text, "grounding": grounding_label, "confidence": confidence}


DB = {"category": "database_failure", "confidence": "high", "ambiguous": False}


@pytest.mark.parametrize(
    "technical,reason",
    [
        ({"category": "unknown", "confidence": "none"}, "could not identify"),
        ({**DB, "ambiguous": True, "ambiguous_with": ["dependency_timeout"]}, "ambiguous"),
        ({**DB, "confidence": "low"}, "confidence is 'low'"),
    ],
)
def test_confirmation_needs_an_established_failure_category(technical, reason):
    result = grounding.verify_root_cause(
        True, [_hypothesis("Database deadlock on the orders table")], False, technical
    )

    assert result["confirmed"] is False
    assert any(reason in r for r in result["reasons"])
    assert all(r.startswith("Root cause confirmation was withheld") for r in result["reasons"])


def test_confirmation_needs_a_hypothesis_matching_the_category():
    result = grounding.verify_root_cause(
        True, [_hypothesis("A race condition in the order state machine")], False, DB
    )

    assert result["confirmed"] is False
    assert any("database_failure' mechanism" in r for r in result["reasons"])


def test_consistent_hypothesis_is_still_confirmed():
    result = grounding.verify_root_cause(
        True,
        [_hypothesis("A race condition"), _hypothesis("Database deadlock on orders")],
        False,
        DB,
    )

    assert result["confirmed"] is True
    assert result["supported_by"] == ["Database deadlock on orders"]


def test_legacy_callers_without_classification_keep_original_rules():
    result = grounding.verify_root_cause(True, [_hypothesis("anything")], False)

    assert result["confirmed"] is True


def test_hypothesis_category_matching():
    assert grounding.hypothesis_matches_category("OOM killer stopped workers",
                                                 "resource_exhaustion")
    assert not grounding.hypothesis_matches_category("bad deploy", "database_failure")
    assert not grounding.hypothesis_matches_category("anything", "unknown")
    assert not grounding.hypothesis_matches_category("anything", "not-a-category")


def test_graph_withholds_confirmation_for_unestablished_mechanism():
    from incident_copilot import investigation_graph as graph

    logs = [log("order state invariant violated id=9")] * 3
    state = {"incident": {"title": "t"}, "current_logs": logs,
             "retrieved_evidence": {"runbooks": [], "historical_incidents": []}}
    state.update(graph.classify_node(state))
    state["report"] = {
        "incident_summary": "s",
        "observed_facts": [{"statement": "Invariant violated.", "evidence_ids": ["LOG-1"]}],
        "possible_causes": [{"hypothesis": "Race condition in the state machine",
                             "confidence": "High", "evidence_ids": ["LOG-1", "LOG-2"]}],
        "recommended_checks": [],
        "root_cause_confirmed": True,
        "limitations": [],
    }

    report = graph.verify_node(state)["report"]

    assert report["root_cause_confirmed"] is False
    assert report["possible_causes"][0]["grounding"] == "log_supported"  # citations valid
    assert any("could not identify the failure category" in l for l in report["limitations"])
