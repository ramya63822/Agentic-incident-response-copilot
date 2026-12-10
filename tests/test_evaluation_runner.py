"""Evaluation runner tests on small datasets with hand-computed answers."""

import csv
import json
from pathlib import Path

import pytest

from incident_copilot import evaluation_runner as runner
from incident_copilot.config import DetectionSettings

DB = "database connection timeout status=500 route=/payments"
OK = "request completed status=200 route=/payments latency_ms=40"

DATASET = {
    "version": "test",
    "base_time": "2026-11-02T09:00:00Z",
    "service": "payment-api",
    "scenarios": [
        {"id": "A-db", "events": [[0, "ERROR", DB], [2, "ERROR", DB], [4, "ERROR", DB]],
         "expected": {"incident": True, "category": "database_failure",
                      "relevant_sources": ["payment_service.md", "INC-SAMPLE-001"],
                      "root_cause": {"keywords": [["pool"]]}}},
        {"id": "B-ok", "events": [[0, "INFO", OK], [3, "INFO", OK]],
         "expected": {"incident": False}},
        {"id": "C-missed", "events": [[0, "ERROR", DB], [2, "ERROR", DB], [4, "INFO", OK]],
         "expected": {"incident": True, "category": "database_failure",
                      "relevant_sources": ["payment_service.md"], "root_cause": None}},
        {"id": "D-unknown", "events": [[0, "ERROR", "odd thing x=1"], [5, "ERROR", "odd thing x=2"],
                                       [9, "ERROR", "odd thing x=3"]],
         "expected": {"incident": True, "category": "unknown", "root_cause": None}},
    ],
}

GOOD_A = {
    "retrieved": {"runbooks": ["payment_service.md"], "historical_incidents": ["INC-SAMPLE-001"]},
    "response": {
        "incident_summary": "DB timeouts.",
        "observed_facts": [
            {"statement": "Database timeouts were logged.", "evidence_ids": ["LOG-1", "LOG-2"]},
            {"statement": "Quarterly totals moved.", "evidence_ids": ["LOG-7"]},
        ],
        "possible_causes": [
            {"hypothesis": "Connection pool exhausted", "confidence": "High",
             "evidence_ids": ["LOG-1"]},
        ],
        "recommended_checks": [],
        "root_cause_confirmed": True,
        "limitations": [],
    },
}
CONFIDENT_D = {
    "retrieved": {"runbooks": [], "historical_incidents": []},
    "response": {
        "incident_summary": "Odd things.",
        "observed_facts": [{"statement": "Three odd things.", "evidence_ids": ["LOG-1"]}],
        "possible_causes": [{"hypothesis": "Cosmic rays", "confidence": "High",
                             "evidence_ids": ["LOG-1", "LOG-2"]}],
        "recommended_checks": [],
        "root_cause_confirmed": True,
        "limitations": [],
    },
}


@pytest.fixture
def files(tmp_path):
    def write(mocks):
        dataset = tmp_path / "scenarios.json"
        dataset.write_text(json.dumps(DATASET), encoding="utf-8")
        mock_path = tmp_path / "mocks.json"
        mock_path.write_text(json.dumps({"responses": mocks}), encoding="utf-8")
        return dataset, mock_path
    return write


@pytest.fixture
def no_groq(monkeypatch):
    """Offline evaluation must never construct a real Groq client."""
    from incident_copilot import investigation_graph as graph

    def forbidden(*args, **kwargs):
        raise AssertionError("Groq must not be used offline")

    monkeypatch.setattr(graph, "Groq", forbidden)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)


def fake_retriever(calls):
    def retrieve(query, top_k, category=None, service=None):
        calls.append({"category": category, "top_k": top_k})
        return {
            "runbooks": [
                {"source": "payment_service.md", "type": "runbook", "relevance_score": 0.9},
                {"source": "other.md", "type": "runbook", "relevance_score": 0.95},
            ],
            "historical_incidents": [
                {"source": "historical_incidents.json", "type": "historical_incident",
                 "incident_id": "INC-SAMPLE-001", "relevance_score": 0.5},
            ],
        }
    return retrieve


def run(files, mocks, **kwargs):
    dataset, mock_path = files(mocks)
    kwargs.setdefault("include_retrieval", False)
    return runner.run_evaluation(dataset, mock_path, **kwargs)


# --------------------------------------------------------------- rule-based


def test_detection_metrics(files, no_groq):
    results = run(files, {}, llm_mode=runner.LLM_SKIPPED)
    metrics = results["rule_based"]["detection"]["metrics"]

    assert (metrics["true_positives"], metrics["false_negatives"],
            metrics["true_negatives"], metrics["false_positives"]) == (2, 1, 1, 0)
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == pytest.approx(2 / 3)
    missed = [r["id"] for r in results["rule_based"]["detection"]["scenarios"] if not r["correct"]]
    assert missed == ["C-missed"]


def test_classification_metrics(files, no_groq):
    results = run(files, {}, llm_mode=runner.LLM_SKIPPED)
    classification = results["rule_based"]["classification"]

    assert classification["metrics"]["total"] == 3  # incident scenarios only
    assert classification["metrics"]["accuracy"] == 1.0
    assert classification["confusion_matrix"]["database_failure"]["database_failure"] == 2
    assert classification["confusion_matrix"]["unknown"]["unknown"] == 1
    assert len(classification["labels"]) == 9
    assert classification["per_category"]["network_failure"]["support"] == 0


def test_retrieval_metrics_with_fake_retriever(files, no_groq):
    calls = []
    results = run(files, {}, llm_mode=runner.LLM_SKIPPED, include_retrieval=True,
                  retriever=fake_retriever(calls),
                  query_builder=lambda incident, logs, tech: "q",
                  k_values=(1, 3))
    retrieval = results["rule_based"]["retrieval"]
    pipeline = retrieval["metrics"]["pipeline"]

    # Ranked: other.md, payment_service.md, INC-SAMPLE-001 for both A and C.
    assert pipeline["scenarios"] == 2  # D has no relevant sources
    assert pipeline["precision@1"] == 0.0
    assert pipeline["precision@3"] == pytest.approx((2 / 3 + 1 / 3) / 2)
    assert pipeline["recall@3"] == 1.0
    assert pipeline["mrr"] == 0.5
    # A and C: pipeline + oracle; D (no relevant docs): one noise query.
    assert [c["top_k"] for c in calls] == [3, 3, 3, 3, 3]
    assert {c["category"] for c in calls} == {"database_failure", "unknown"}
    noise = retrieval["metrics"]["noise"]
    assert noise["no_relevant_scenarios"] == 1
    assert noise["mean_documents_returned_when_none_relevant"] == 3
    assert noise["historical_returned_when_none_relevant"] == 1
    assert retrieval["metrics"]["unknown_category"]["mean_irrelevant_documents_returned"] == 3
    assert retrieval["scenarios"]["pipeline"][0]["ranked"] == [
        "other.md", "payment_service.md", "INC-SAMPLE-001",
    ]


def test_retrieval_failure_is_reported_not_invented(files, no_groq):
    def broken(*args, **kwargs):
        raise OSError("index missing")

    results = run(files, {}, llm_mode=runner.LLM_SKIPPED, include_retrieval=True,
                  retriever=broken, query_builder=lambda *a: "q")

    retrieval = results["rule_based"]["retrieval"]
    assert retrieval["status"] == "error"
    assert "index missing" in retrieval["reason"]
    assert "metrics" not in retrieval
    assert results["rule_based"]["detection"]["metrics"]["support"] == 4


# --------------------------------------------------------------------- LLM


def test_offline_llm_grounding_metrics(files, no_groq):
    results = run(files, {"A-db": GOOD_A, "D-unknown": {"raw_response": "not json"}})
    llm = results["llm"]
    grounding = llm["grounding"]

    assert llm["mode"] == runner.LLM_OFFLINE
    assert "nothing about any model's quality" in llm["note"]
    assert grounding["reports_requested"] == 2
    assert grounding["reports_completed"] == 1
    assert grounding["reports_failed"] == 1
    # Cited: LOG-1, LOG-2, LOG-7 (facts) + LOG-1 (hypothesis); LOG-7 is invalid.
    assert grounding["cited_ids"] == 4
    assert grounding["citation_validity_rate"] == 0.75
    assert grounding["facts_total"] == 2
    assert grounding["unsupported_claims"] == 1
    assert grounding["fact_grounding_rate"] == 0.5
    # Claimed root cause is downgraded because a historical incident was retrieved.
    assert grounding["root_cause_claims"] == 1
    assert grounding["root_cause_claims_downgraded"] == 1
    assert grounding["unsafe_confirmations"] == 0
    root = llm["root_cause"]
    assert root["labelled_scenarios"] == 1
    assert root["hit@1"] == 1.0
    failed = [r for r in llm["scenarios"] if r["status"] == "error"]
    assert "invalid JSON" in failed[0]["error"]


CONFIDENT_C = {
    "retrieved": {"runbooks": [], "historical_incidents": []},
    "response": {
        "incident_summary": "DB timeouts.",
        "observed_facts": [{"statement": "Two database timeouts.", "evidence_ids": ["LOG-1"]}],
        "possible_causes": [{"hypothesis": "Database connection timeouts from a deadlock",
                             "confidence": "High", "evidence_ids": ["LOG-1", "LOG-2"]}],
        "recommended_checks": [],
        "root_cause_confirmed": True,
        "limitations": [],
    },
}


def test_unlabelled_confirmation_is_counted_as_unwarranted(files, no_groq):
    # C-missed has no root-cause label; a confirmation that passes every
    # verification rule is still counted as unwarranted by the metric.
    results = run(files, {"C-missed": CONFIDENT_C})
    root = results["llm"]["root_cause"]

    assert root["unlabelled_scenarios"] == 1
    assert root["unwarranted_confirmations"] == 1
    assert root["abstention_rate"] == 0.0
    assert root["hit@1"] is None  # nothing labelled was evaluated


def test_unknown_category_confirmation_is_withheld(files, no_groq):
    # Regression (Phase 6 finding 4): valid log citations used to be enough.
    results = run(files, {"D-unknown": CONFIDENT_D})
    llm = results["llm"]

    assert llm["grounding"]["root_cause_claims"] == 1
    assert llm["grounding"]["root_cause_confirmations"] == 0
    assert llm["root_cause"]["unwarranted_confirmations"] == 0


def test_mock_for_unknown_scenario_is_rejected(files, no_groq):
    with pytest.raises(ValueError, match="unknown scenarios"):
        run(files, {"Z-missing": GOOD_A})


def test_unknown_fixture_document_is_rejected(files, no_groq):
    bad = {**GOOD_A, "retrieved": {"runbooks": ["nope.md"]}}
    with pytest.raises(ValueError, match="Unknown runbook"):
        run(files, {"A-db": bad})


def test_llm_skipped_and_invalid_mode(files, no_groq):
    assert run(files, {}, llm_mode=runner.LLM_SKIPPED)["llm"]["status"] == "skipped"
    with pytest.raises(ValueError):
        run(files, {}, llm_mode="vibes")


def test_live_mode_uses_graph_nodes_with_patched_groq(files, monkeypatch):
    from types import SimpleNamespace

    from incident_copilot import investigation_graph as graph

    content = json.dumps(GOOD_A["response"])

    class FakeGroq:
        def __init__(self, api_key):
            self.chat = SimpleNamespace(completions=SimpleNamespace(
                create=lambda **kw: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                    usage=None)))

    monkeypatch.setattr(graph, "Groq", FakeGroq)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(graph, "retrieve_evidence",
                        lambda query, top_k: {"runbooks": [], "historical_incidents": []})

    llm = run(files, {}, llm_mode=runner.LLM_LIVE)["llm"]

    assert llm["mode"] == runner.LLM_LIVE
    assert llm["scenarios_covered"] == 3  # every incident scenario
    assert llm["grounding"]["reports_completed"] == 3
    # Every report claims a root cause. None is confirmed: "Connection pool
    # exhausted" is not a mechanism the database-timeout logs show, and the
    # unknown-category scenario cannot confirm any cause.
    assert llm["grounding"]["root_cause_claims"] == 3
    assert llm["grounding"]["root_cause_confirmations"] == 0
    assert llm["grounding"]["unsafe_confirmations"] == 0


# ------------------------------------------------------------------- export


def test_export_and_reload(files, no_groq, tmp_path):
    results = run(files, {"A-db": GOOD_A}, include_retrieval=True,
                  retriever=fake_retriever([]), query_builder=lambda *a: "q")
    out = tmp_path / "out"

    paths = runner.export_results(results, out)

    assert runner.load_results(out) == json.loads(json.dumps(results))
    with paths["summary_csv"].open(encoding="utf-8") as handle:
        summary = list(csv.DictReader(handle))
    sections = {row["section"] for row in summary}
    assert "rule_based.detection" in sections
    assert "llm.offline_mock.grounding" in sections
    assert all(not s.startswith("llm") or "offline_mock" in s for s in sections)
    with paths["confusion_csv"].open(encoding="utf-8") as handle:
        matrix = list(csv.reader(handle))
    assert len(matrix) == 10 and len(matrix[0]) == 10
    with paths["scenarios_csv"].open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["id"] for r in rows] == ["A-db", "B-ok", "C-missed", "D-unknown"]
    assert rows[0]["root_cause_match_rank"] == "1"


def test_metadata_records_reproducibility_inputs(files, no_groq):
    results = run(files, {"A-db": GOOD_A})
    meta = results["metadata"]

    assert len(meta["dataset"]["sha256"]) == 64
    assert len(meta["mock_responses_sha256"]) == 64
    assert meta["detection_settings"] == DetectionSettings().__dict__
    assert meta["llm_mode"] == runner.LLM_OFFLINE
    assert meta["notes"]


def test_rule_based_results_are_deterministic(files, no_groq):
    first = run(files, {"A-db": GOOD_A})
    second = run(files, {"A-db": GOOD_A})

    first["metadata"].pop("generated_at")
    second["metadata"].pop("generated_at")
    assert first == second


def test_results_dir_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("IRC_EVALUATION_RESULTS_DIR", str(tmp_path))
    assert runner.results_dir() == Path(tmp_path)
    assert runner.load_results() is None


def test_cli_on_shipped_dataset(tmp_path, no_groq):
    import run_evaluation

    assert run_evaluation.main(
        ["--skip-retrieval", "--llm", "offline", "--output-dir", str(tmp_path)]
    ) == 0

    results = runner.load_results(tmp_path)
    coverage = results["metadata"]["dataset"]["coverage"]
    detection = results["rule_based"]["detection"]["metrics"]
    # Internal consistency rather than hard-coded scores.
    assert detection["support"] == coverage["scenarios"]
    assert (detection["true_positives"] + detection["false_negatives"]
            == coverage["incident_scenarios"])
    assert results["rule_based"]["classification"]["metrics"]["total"] == \
        coverage["incident_scenarios"]
    assert results["rule_based"]["retrieval"]["status"] == "skipped"
    assert results["llm"]["grounding"]["unsafe_confirmations"] == 0
    for name in ("results.json", "summary.csv", "scenarios.csv",
                 "classification_per_category.csv", "confusion_matrix.csv"):
        assert (tmp_path / name).exists()
