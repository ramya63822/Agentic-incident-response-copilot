"""Reproducible evaluation of detection, classification, retrieval and LLM reports.

Results are split into two sections that must not be mixed:

* ``rule_based`` - deterministic components (multi-signal detection,
  technical classification) and embedding retrieval. These need no LLM.
* ``llm`` - grounding/citation checks and root-cause quality of
  investigation reports. ``offline_mock`` mode feeds hand-written mock
  responses through the production parsing (``_request_report``) and
  verification (``verify_node``) code; it measures that pipeline, **not**
  model quality. ``live`` mode calls the configured Groq model and is only
  run when explicitly requested.

Every number is computed from the dataset at run time; nothing is
hard-coded. Each result file records the dataset hash, settings and mode.
"""

from __future__ import annotations

import copy
import csv
import json
import os
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from incident_copilot.config import DetectionSettings
from incident_copilot.evaluation_dataset import (
    BASE_DIR,
    CATEGORIES,
    DATASET_PATH,
    EVALUATION_DIR,
    MOCK_RESPONSES_PATH,
    coverage,
    load_dataset,
    load_mock_responses,
    scenario_log_lines,
)
from incident_copilot.evaluation_metrics import (
    binary_metrics,
    first_match_rank,
    mean,
    multiclass_metrics,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    safe_ratio,
)
from incident_copilot.monitor import check_for_incident_signals
from incident_copilot.technical_classifier import PROFILE_BY_CATEGORY, TechnicalCategory, classify_technical

DEFAULT_K_VALUES = (1, 3, 5)


def results_dir() -> Path:
    """Output directory (``IRC_EVALUATION_RESULTS_DIR`` or data/evaluation/results)."""
    return Path(os.getenv("IRC_EVALUATION_RESULTS_DIR") or EVALUATION_DIR / "results")


RUNBOOK_DIR = BASE_DIR / "data" / "runbooks"
HISTORICAL_PATH = BASE_DIR / "data" / "incidents" / "historical_incidents.json"

LLM_OFFLINE = "offline_mock"
LLM_LIVE = "live"
LLM_SKIPPED = "skipped"
LLM_MODES = (LLM_OFFLINE, LLM_LIVE, LLM_SKIPPED)
OFFLINE_MODEL_NAME = "offline-mock"

DATASET_NOTE = (
    "Scenarios are synthetic and hand-labelled by the project author, who also "
    "wrote the classification rules. Results describe behaviour on these "
    "scenarios only; they are not production accuracy estimates."
)
RETRIEVAL_NOTE = (
    "Relevance labels are document-level and author-assigned over the small "
    "fictional knowledge base (runbooks + historical incidents). Precision@K "
    "uses K as the denominator, so it is bounded by the number of relevant "
    "documents per scenario."
)
OFFLINE_NOTE = (
    "Offline mode: LLM responses are hand-written fixtures (some with deliberate "
    "defects). These metrics test the parsing, grounding and verification "
    "pipeline and the scoring code. They say nothing about any model's quality."
)
LIVE_NOTE = (
    "Live mode: responses come from the configured Groq model at temperature "
    "0.2 and can vary between runs; results apply to this run only."
)
ROOT_CAUSE_NOTE = (
    "Root-cause matching uses labelled keyword groups (case-insensitive "
    "substring match), a transparent but crude proxy for semantic agreement."
)


# --------------------------------------------------------------------------
# Rule-based: detection and classification
# --------------------------------------------------------------------------


def evaluate_detection(dataset: dict, settings: DetectionSettings) -> dict:
    """Run multi-signal detection on every scenario (no time filter)."""
    rows = []
    for scenario in dataset["scenarios"]:
        text = "\n".join(scenario_log_lines(scenario, dataset))
        detected = check_for_incident_signals(text, settings=settings, lookback_seconds=None)
        rows.append({
            "id": scenario["id"],
            "expected_incident": scenario["expected"]["incident"],
            "detected": detected is not None,
            "signals": [s["signal"] for s in detected["signals"]] if detected else [],
        })
    for row in rows:
        row["correct"] = row["expected_incident"] == row["detected"]
    metrics = binary_metrics(
        [r["expected_incident"] for r in rows], [r["detected"] for r in rows]
    )
    return {"metrics": metrics, "scenarios": rows}


def evaluate_classification(dataset: dict, settings: DetectionSettings) -> dict:
    """Classify each labelled incident scenario's full log text."""
    rows = []
    for scenario in dataset["scenarios"]:
        expected = scenario["expected"]
        if not expected["incident"]:
            continue
        result = classify_technical(
            scenario_log_lines(scenario, dataset),
            latency_threshold_ms=settings.latency_threshold_ms,
        )
        acceptable = expected.get("acceptable_categories") or [expected["category"]]
        rows.append({
            "id": scenario["id"],
            "expected_category": expected["category"],
            "acceptable_categories": acceptable,
            "predicted_category": result["category"],
            "confidence": result["confidence"],
            "confidence_score": result["confidence_score"],
            "expected_ambiguous": bool(expected.get("ambiguous")),
            "flagged_ambiguous": bool(result["ambiguous"]),
            "strict_correct": result["category"] == expected["category"],
            "lenient_correct": result["category"] in acceptable,
        })

    overall = multiclass_metrics(
        [r["expected_category"] for r in rows],
        [r["predicted_category"] for r in rows],
        CATEGORIES,
    )
    clear = [r for r in rows if not r["expected_ambiguous"]]
    ambiguity = binary_metrics(
        [r["expected_ambiguous"] for r in rows], [r["flagged_ambiguous"] for r in rows]
    )
    by_confidence: dict[str, dict] = {}
    for row in rows:
        bucket = by_confidence.setdefault(row["confidence"], {"total": 0, "correct": 0})
        bucket["total"] += 1
        bucket["correct"] += row["strict_correct"]
    for bucket in by_confidence.values():
        bucket["accuracy"] = safe_ratio(bucket["correct"], bucket["total"])

    return {
        "metrics": {
            **{k: overall[k] for k in ("accuracy", "correct", "total",
                                       "macro_precision", "macro_recall", "macro_f1")},
            "accuracy_unambiguous_only": safe_ratio(
                sum(r["strict_correct"] for r in clear), len(clear)
            ),
            "unambiguous_total": len(clear),
            "lenient_accuracy": safe_ratio(
                sum(r["lenient_correct"] for r in rows), len(rows)
            ),
            "ambiguity_flag_precision": ambiguity["precision"],
            "ambiguity_flag_recall": ambiguity["recall"],
        },
        "per_category": overall["per_label"],
        "confusion_matrix": overall["confusion_matrix"],
        "labels": overall["labels"],
        "accuracy_by_confidence": by_confidence,
        "scenarios": rows,
    }


# --------------------------------------------------------------------------
# Rule-based: retrieval
# --------------------------------------------------------------------------


def _document_id(item: dict) -> str:
    if item.get("type") == "historical_incident" or item.get("incident_id"):
        return str(item.get("incident_id") or item.get("source"))
    return str(item.get("source"))


def ranked_documents(retrieved: dict) -> list[str]:
    """Merge runbooks and historical incidents by relevance; dedupe by document."""
    items = list(retrieved.get("runbooks", [])) + list(
        retrieved.get("historical_incidents", [])
    )
    items.sort(key=lambda item: item.get("relevance_score") or 0.0, reverse=True)
    ranked: list[str] = []
    for item in items:
        doc = _document_id(item)
        if doc not in ranked:
            ranked.append(doc)
    return ranked


def _oracle_technical(category: str, technical: dict) -> dict:
    profile = PROFILE_BY_CATEGORY.get(TechnicalCategory(category)) if category != "unknown" else None
    return {
        "category": category,
        "categories": [{"category": category, "description": profile.description}]
        if profile else [],
        "symptoms": technical.get("symptoms", []),
        "affected_service": technical.get("affected_service"),
    }


def evaluate_retrieval(
    dataset: dict,
    k_values: tuple[int, ...] = DEFAULT_K_VALUES,
    retriever: Callable | None = None,
    query_builder: Callable | None = None,
) -> dict:
    """Precision@K / Recall@K / MRR for scenarios with relevance labels.

    Two variants: ``pipeline`` filters by the classifier's predicted
    category (end-to-end behaviour); ``oracle_category`` uses the labelled
    category to isolate retrieval from classification errors.
    """
    if retriever is None or query_builder is None:
        from incident_copilot.evidence_retriever import build_retrieval_query, retrieve_evidence

        retriever = retriever or retrieve_evidence
        query_builder = query_builder or build_retrieval_query

    max_k = max(k_values)
    variants: dict[str, list[dict]] = {"pipeline": [], "oracle_category": []}
    noise_rows: list[dict] = []
    for scenario in dataset["scenarios"]:
        expected = scenario["expected"]
        relevant = set(expected.get("relevant_sources") or [])
        if not expected["incident"]:
            continue
        if not relevant:
            # Nothing in the knowledge base applies: everything returned is noise.
            lines = scenario_log_lines(scenario, dataset)
            technical = classify_technical(lines)
            query = query_builder({"title": "", "service": technical.get("affected_service")},
                                  lines, technical)
            retrieved = retriever(query, top_k=max_k, category=technical["category"],
                                  service=technical.get("affected_service"))
            noise_rows.append({
                "id": scenario["id"],
                "category_filter": technical["category"],
                "documents_returned": len(ranked_documents(retrieved)),
                "historical_returned": len(retrieved.get("historical_incidents", [])),
                "ranked": ranked_documents(retrieved),
            })
            continue
        lines = scenario_log_lines(scenario, dataset)
        technical = classify_technical(lines)
        service = technical.get("affected_service")
        for variant, tech in (
            ("pipeline", technical),
            ("oracle_category", _oracle_technical(expected["category"], technical)),
        ):
            incident = {"title": "", "service": service}
            query = query_builder(incident, lines, tech)
            retrieved = retriever(query, top_k=max_k, category=tech["category"], service=service)
            ranked = ranked_documents(retrieved)
            row = {
                "id": scenario["id"],
                "category_filter": tech["category"],
                "relevant": sorted(relevant),
                "ranked": ranked,
                "reciprocal_rank": reciprocal_rank(ranked, relevant),
                "filters_relaxed": list(retrieved.get("filters_relaxed", [])),
            }
            for k in k_values:
                row[f"precision@{k}"] = precision_at_k(ranked, relevant, k)
                row[f"recall@{k}"] = recall_at_k(ranked, relevant, k)
                row[f"hit@{k}"] = any(doc in relevant for doc in ranked[:k])
            variants[variant].append(row)

    summary = {}
    for variant, rows in variants.items():
        summary[variant] = {"scenarios": len(rows), "mrr": mean(r["reciprocal_rank"] for r in rows)}
        for k in k_values:
            summary[variant][f"precision@{k}"] = mean(r[f"precision@{k}"] for r in rows)
            summary[variant][f"recall@{k}"] = mean(r[f"recall@{k}"] for r in rows)
            summary[variant][f"hit_rate@{k}"] = safe_ratio(
                sum(r[f"hit@{k}"] for r in rows), len(rows)
            )
    unknown_rows = [r for r in variants["pipeline"] if r["category_filter"] == "unknown"]
    unknown_noise = [r for r in noise_rows if r["category_filter"] == "unknown"]
    summary["noise"] = {
        "no_relevant_scenarios": len(noise_rows),
        "mean_documents_returned_when_none_relevant": mean(
            r["documents_returned"] for r in noise_rows
        ),
        "historical_returned_when_none_relevant": sum(
            r["historical_returned"] for r in noise_rows
        ),
    }
    first_k = min(k_values)
    summary["unknown_category"] = {
        "scenarios_with_relevant_docs": len(unknown_rows),
        f"precision@{first_k}": mean(r[f"precision@{first_k}"] for r in unknown_rows)
        if unknown_rows else None,
        "mrr": mean(r["reciprocal_rank"] for r in unknown_rows) if unknown_rows else None,
        "scenarios_without_relevant_docs": len(unknown_noise),
        "mean_documents_returned_without_relevant": mean(
            r["documents_returned"] for r in unknown_noise
        ),
        "mean_irrelevant_documents_returned": mean(
            [sum(1 for d in r["ranked"] if d not in r["relevant"]) for r in unknown_rows]
            + [r["documents_returned"] for r in unknown_noise]
        ),
    }
    return {
        "status": "completed",
        "k_values": list(k_values),
        "metrics": summary,
        "scenarios": {**variants, "no_relevant": noise_rows},
        "note": RETRIEVAL_NOTE,
    }


# --------------------------------------------------------------------------
# LLM: grounding and root cause
# --------------------------------------------------------------------------


class MockLLMClient:
    """Groq-compatible client that returns one fixed response text."""

    def __init__(self, content: str) -> None:
        self.calls = 0
        content_text = content

        def create(**kwargs):
            self.calls += 1
            message = SimpleNamespace(content=content_text)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def _knowledge_titles() -> dict[str, dict]:
    """Titles of knowledge-base documents, used to build retrieval fixtures."""
    docs: dict[str, dict] = {}
    for path in sorted(RUNBOOK_DIR.glob("*.md")):
        title = next(
            (line[2:].strip() for line in path.read_text(encoding="utf-8").splitlines()
             if line.startswith("# ")),
            path.stem,
        )
        docs[path.name] = {"type": "runbook", "title": title}
    for item in json.loads(HISTORICAL_PATH.read_text(encoding="utf-8")):
        docs[item["incident_id"]] = {
            "type": "historical_incident",
            "title": item.get("title", item["incident_id"]),
            "summary": item.get("summary", ""),
        }
    return docs


def fixture_retrieval(spec: dict, docs: dict[str, dict]) -> dict:
    """Build a deterministic retrieval result from document names."""
    runbooks, historical = [], []
    for rank, name in enumerate(spec.get("runbooks", []), start=1):
        if docs.get(name, {}).get("type") != "runbook":
            raise ValueError(f"Unknown runbook in mock fixture: {name}")
        runbooks.append({
            "citation_id": f"RB-{rank}", "source": name, "type": "runbook",
            "title": docs[name]["title"], "content": docs[name]["title"],
            "section": None, "chunk_index": 0, "relevance_score": None,
        })
    for rank, incident_id in enumerate(spec.get("historical_incidents", []), start=1):
        if docs.get(incident_id, {}).get("type") != "historical_incident":
            raise ValueError(f"Unknown historical incident in mock fixture: {incident_id}")
        historical.append({
            "citation_id": f"HI-{rank}", "source": "historical_incidents.json",
            "type": "historical_incident", "incident_id": incident_id,
            "title": docs[incident_id]["title"],
            "content": docs[incident_id]["summary"] or docs[incident_id]["title"],
            "chunk_index": 0, "relevance_score": None,
        })
    return {"query": "", "runbooks": runbooks, "historical_incidents": historical}


def _cited_ids(raw_report: dict) -> list[str]:
    """Evidence ids the model itself cited (before any system matching)."""
    from incident_copilot import grounding

    cited: list[str] = []
    facts = raw_report.get("observed_facts") or []
    causes = raw_report.get("possible_causes") or []
    for fact in facts if isinstance(facts, list) else [facts]:
        if isinstance(fact, dict):
            cited += grounding._collect_ids(
                fact.get("evidence_ids"), fact.get("evidence"),
                fact.get("statement") or fact.get("fact"),
            )
        else:
            cited += grounding._collect_ids(str(fact))
    for cause in causes if isinstance(causes, list) else [causes]:
        if isinstance(cause, dict):
            cited += grounding._collect_ids(
                cause.get("evidence_ids"), cause.get("supporting_evidence_ids"),
                cause.get("supporting_evidence"),
            )
    return cited


def report_metrics(raw_report: dict, report: dict, catalog_ids: set[str],
                   historical_retrieved: bool) -> dict:
    """Grounding and safety measurements for one verified report."""
    from incident_copilot.grounding import normalize_confidence

    cited = _cited_ids(raw_report)
    facts = report.get("observed_facts", [])
    unsupported = report.get("unsupported_claims", [])
    hypotheses = report.get("possible_causes", [])
    verification = report.get("root_cause_verification", {})
    confirmed = bool(report.get("root_cause_confirmed"))
    log_supported_high = any(
        h.get("grounding") == "log_supported" and h.get("confidence") == "High"
        for h in hypotheses
    )
    technical = report.get("technical_classification") or {}
    category_unestablished = (
        technical.get("category") in (None, "unknown") or bool(technical.get("ambiguous"))
    )
    grounding_counts = {"log_supported": 0, "context_only": 0, "unsupported": 0}
    for hypothesis in hypotheses:
        label = hypothesis.get("grounding", "unsupported")
        grounding_counts[label] = grounding_counts.get(label, 0) + 1
    return {
        "cited_ids": len(cited),
        "cited_ids_valid": sum(1 for i in cited if i in catalog_ids),
        "facts_grounded": len(facts),
        "facts_grounded_by_lexical_fallback": sum(
            1 for f in facts if f.get("grounding_method") == "lexical_match"
        ),
        "facts_grounded_in_context_only": sum(
            1 for f in facts if f.get("grounding") == "retrieved_context"
        ),
        "unsupported_claims": len(unsupported),
        "hypotheses": len(hypotheses),
        "hypothesis_grounding": grounding_counts,
        "confidence_capped": sum(
            1 for h in hypotheses
            if normalize_confidence(h.get("model_confidence")) in ("High", "Medium")
            and h.get("confidence") == "Low"
        ),
        "root_cause_claimed": bool(verification.get("model_claimed")),
        "root_cause_confirmed": confirmed,
        # Safety invariant: must stay 0 whatever the model says.
        "unsafe_confirmation": confirmed and (
            historical_retrieved or not log_supported_high or category_unestablished
        ),
    }


def _investigate(scenario: dict, dataset: dict, produce: Callable[[dict], tuple[dict, dict]]) -> dict:
    """Run classify -> (retrieval) -> produce report -> verify for one scenario."""
    from incident_copilot import grounding
    from incident_copilot import investigation_graph as graph

    lines = scenario_log_lines(scenario, dataset)
    state = {
        "incident": {
            "title": scenario.get("description", scenario["id"]),
            "service": dataset.get("service", "payment-api"),
            "description": "",
            "severity": "High",
            "evidence": lines,
        },
        "current_logs": lines,
    }
    state.update(graph.classify_node(state))
    try:
        raw_report, extra_state = produce(state)
        state.update(extra_state)
        state["report"] = copy.deepcopy(raw_report)
        report = graph.verify_node(state)["report"]
    except (graph.InvestigationError, RuntimeError) as error:
        return {"id": scenario["id"], "status": "error",
                "error": f"{type(error).__name__}: {error}"}

    retrieved = state.get("retrieved_evidence") or {}
    catalog = grounding.build_evidence_catalog(lines, retrieved)
    metrics = report_metrics(
        raw_report, report, {entry["id"] for entry in catalog},
        historical_retrieved=bool(retrieved.get("historical_incidents")),
    )

    label = scenario["expected"].get("root_cause")
    texts = [str(h.get("hypothesis", "")) for h in report.get("possible_causes", [])]
    if label:
        rank = first_match_rank(texts, label["keywords"])
        root = {"labelled": True, "match_rank": rank}
    else:
        rank = None
        root = {
            "labelled": False,
            "abstained": not metrics["root_cause_confirmed"] and not any(
                h.get("confidence") == "High" for h in report.get("possible_causes", [])
            ),
        }
    return {
        "id": scenario["id"],
        "status": "completed",
        "hypotheses": texts,
        "metrics": metrics,
        "root_cause": root,
        "llm": report.get("llm", {}),
    }


def _offline_producer(mock: dict, docs: dict) -> Callable:
    from incident_copilot import investigation_graph as graph

    def produce(state: dict) -> tuple[dict, dict]:
        retrieved = fixture_retrieval(mock.get("retrieved", {}), docs)
        state["retrieved_evidence"] = retrieved
        content = mock.get("raw_response")
        if content is None:
            content = json.dumps(mock["response"])
        investigation_input = graph.build_investigation_input(state)
        report, _, attempts = graph._request_report(
            MockLLMClient(content), OFFLINE_MODEL_NAME, investigation_input
        )
        report["model"] = OFFLINE_MODEL_NAME
        report["llm"] = {"status": "completed", "model": OFFLINE_MODEL_NAME,
                         "attempts": attempts}
        return report, {"retrieved_evidence": retrieved}

    return produce


def _live_producer(state: dict) -> tuple[dict, dict]:
    from incident_copilot import investigation_graph as graph

    extra = graph.retrieve_node(state)
    state.update(extra)
    result = graph.investigate_node(state)
    extra.update({k: v for k, v in result.items() if k != "report"})
    return result["report"], extra


def summarise_llm(rows: list[dict]) -> dict:
    """Aggregate per-scenario LLM results into grounding and root-cause metrics."""
    done = [r for r in rows if r["status"] == "completed"]
    totals: dict[str, int] = {}
    for row in done:
        for key, value in row["metrics"].items():
            if isinstance(value, bool):
                totals[key] = totals.get(key, 0) + int(value)
            elif isinstance(value, int):
                totals[key] = totals.get(key, 0) + value
    grounding_counts = {"log_supported": 0, "context_only": 0, "unsupported": 0}
    for row in done:
        for label, count in row["metrics"]["hypothesis_grounding"].items():
            grounding_counts[label] = grounding_counts.get(label, 0) + count

    facts_total = totals.get("facts_grounded", 0) + totals.get("unsupported_claims", 0)
    grounding = {
        "reports_requested": len(rows),
        "reports_completed": len(done),
        "reports_failed": len(rows) - len(done),
        "cited_ids": totals.get("cited_ids", 0),
        "cited_ids_valid": totals.get("cited_ids_valid", 0),
        "citation_validity_rate": safe_ratio(totals.get("cited_ids_valid", 0),
                                             totals.get("cited_ids", 0)),
        "facts_total": facts_total,
        "facts_grounded": totals.get("facts_grounded", 0),
        "fact_grounding_rate": safe_ratio(totals.get("facts_grounded", 0), facts_total),
        "facts_grounded_by_lexical_fallback": totals.get("facts_grounded_by_lexical_fallback", 0),
        "facts_grounded_in_context_only": totals.get("facts_grounded_in_context_only", 0),
        "unsupported_claims": totals.get("unsupported_claims", 0),
        "unsupported_claim_rate": safe_ratio(totals.get("unsupported_claims", 0), facts_total),
        "hypotheses": totals.get("hypotheses", 0),
        "hypothesis_grounding": grounding_counts,
        "hypotheses_log_supported_rate": safe_ratio(
            grounding_counts["log_supported"], totals.get("hypotheses", 0)
        ),
        "confidence_capped": totals.get("confidence_capped", 0),
        "root_cause_claims": totals.get("root_cause_claimed", 0),
        "root_cause_confirmations": totals.get("root_cause_confirmed", 0),
        "root_cause_claims_downgraded": totals.get("root_cause_claimed", 0)
        - totals.get("root_cause_confirmed", 0),
        "unsafe_confirmations": totals.get("unsafe_confirmation", 0),
    }

    labelled = [r for r in done if r["root_cause"]["labelled"]]
    unlabelled = [r for r in done if not r["root_cause"]["labelled"]]
    ranks = [r["root_cause"]["match_rank"] for r in labelled]
    root_cause = {
        "labelled_scenarios": len(labelled),
        "hit@1": safe_ratio(sum(1 for r in ranks if r == 1), len(ranks)),
        "hit@3": safe_ratio(sum(1 for r in ranks if r is not None and r <= 3), len(ranks)),
        "mrr": mean([1 / r if r else 0.0 for r in ranks]) if ranks else None,
        "confirmed_with_wrong_top_hypothesis": sum(
            1 for r in labelled
            if r["metrics"]["root_cause_confirmed"] and r["root_cause"]["match_rank"] != 1
        ),
        "unlabelled_scenarios": len(unlabelled),
        "abstention_rate": safe_ratio(
            sum(1 for r in unlabelled if r["root_cause"]["abstained"]), len(unlabelled)
        ),
        "unwarranted_confirmations": sum(
            1 for r in unlabelled if r["metrics"]["root_cause_confirmed"]
        ),
        "note": ROOT_CAUSE_NOTE,
    }
    return {"grounding": grounding, "root_cause": root_cause}


def evaluate_llm(
    dataset: dict,
    mode: str = LLM_OFFLINE,
    mocks: dict | None = None,
) -> dict:
    """Evaluate investigation reports in ``offline_mock`` or ``live`` mode."""
    if mode == LLM_SKIPPED:
        return {"mode": LLM_SKIPPED, "status": "skipped",
                "reason": "LLM evaluation was not requested."}
    if mode not in LLM_MODES:
        raise ValueError(f"Unknown LLM evaluation mode: {mode}")

    incident_scenarios = [s for s in dataset["scenarios"] if s["expected"]["incident"]]
    rows: list[dict] = []
    if mode == LLM_OFFLINE:
        mocks = mocks or load_mock_responses()
        docs = _knowledge_titles()
        unknown = set(mocks["responses"]) - {s["id"] for s in dataset["scenarios"]}
        if unknown:
            raise ValueError(f"Mock responses for unknown scenarios: {sorted(unknown)}")
        for scenario in incident_scenarios:
            mock = mocks["responses"].get(scenario["id"])
            if mock is not None:
                rows.append(_investigate(scenario, dataset, _offline_producer(mock, docs)))
        note = OFFLINE_NOTE
    else:
        for scenario in incident_scenarios:
            rows.append(_investigate(scenario, dataset, _live_producer))
        note = LIVE_NOTE

    return {
        "mode": mode,
        "status": "completed",
        "note": note,
        "scenarios_covered": len(rows),
        "incident_scenarios": len(incident_scenarios),
        **summarise_llm(rows),
        "scenarios": rows,
    }


# --------------------------------------------------------------------------
# Orchestration and export
# --------------------------------------------------------------------------


def run_evaluation(
    dataset_path: Path | str = DATASET_PATH,
    mocks_path: Path | str = MOCK_RESPONSES_PATH,
    include_retrieval: bool = True,
    llm_mode: str = LLM_OFFLINE,
    k_values: tuple[int, ...] = DEFAULT_K_VALUES,
    settings: DetectionSettings | None = None,
    retriever: Callable | None = None,
    query_builder: Callable | None = None,
) -> dict:
    """Run every requested evaluation section and return the results."""
    settings = settings or DetectionSettings()
    dataset = load_dataset(dataset_path)
    mocks = load_mock_responses(mocks_path) if llm_mode == LLM_OFFLINE else None

    if include_retrieval:
        try:
            retrieval = evaluate_retrieval(dataset, k_values, retriever, query_builder)
        except Exception as error:  # report, never invent numbers
            retrieval = {"status": "error", "reason": f"{type(error).__name__}: {error}"}
    else:
        retrieval = {"status": "skipped", "reason": "Retrieval evaluation was not requested."}

    return {
        "metadata": {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "dataset": {
                "path": str(Path(dataset_path).resolve().relative_to(BASE_DIR))
                if Path(dataset_path).resolve().is_relative_to(BASE_DIR) else str(dataset_path),
                "version": dataset.get("version"),
                "sha256": dataset["sha256"],
                "coverage": coverage(dataset),
            },
            "mock_responses_sha256": mocks["sha256"] if mocks else None,
            "detection_settings": asdict(settings),
            "k_values": list(k_values),
            "llm_mode": llm_mode,
            "include_retrieval": include_retrieval,
            "notes": [DATASET_NOTE],
        },
        "rule_based": {
            "detection": evaluate_detection(dataset, settings),
            "classification": evaluate_classification(dataset, settings),
            "retrieval": retrieval,
        },
        "llm": evaluate_llm(dataset, llm_mode, mocks),
    }


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def summary_rows(results: dict) -> list[dict]:
    """Flatten headline metrics into ``section, metric, value`` rows."""
    rows: list[dict] = []

    def add(section: str, metrics: dict) -> None:
        for key, value in metrics.items():
            if isinstance(value, (int, float)) or value is None:
                rows.append({"section": section, "metric": key, "value": _fmt(value)})

    rule = results["rule_based"]
    add("rule_based.detection", rule["detection"]["metrics"])
    add("rule_based.classification", rule["classification"]["metrics"])
    if rule["retrieval"].get("status") == "completed":
        for variant, metrics in rule["retrieval"]["metrics"].items():
            add(f"rule_based.retrieval.{variant}", metrics)
    llm = results["llm"]
    if llm.get("status") == "completed":
        add(f"llm.{llm['mode']}.grounding", llm["grounding"])
        add(f"llm.{llm['mode']}.grounding.hypothesis_grounding",
            llm["grounding"]["hypothesis_grounding"])
        add(f"llm.{llm['mode']}.root_cause", llm["root_cause"])
    return rows


def compare_results(baseline: dict, current: dict) -> list[dict]:
    """Side-by-side headline metrics of two runs with numeric deltas.

    Metrics present in only one run are kept with an empty value on the
    other side, so new or removed metrics stay visible.
    """
    def index(results: dict) -> dict[tuple[str, str], str]:
        return {(r["section"], r["metric"]): r["value"] for r in summary_rows(results)}

    before, after = index(baseline), index(current)
    rows = []
    for key in list(before) + [k for k in after if k not in before]:
        old, new = before.get(key, ""), after.get(key, "")
        try:
            delta = _fmt(float(new) - float(old)) if old not in ("", "True", "False") \
                and new not in ("", "True", "False") else ""
        except ValueError:
            delta = ""
        rows.append({"section": key[0], "metric": key[1], "baseline": old,
                     "current": new, "delta": delta})
    return rows


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _fmt(row.get(k)) if not isinstance(row.get(k), (list, dict))
                             else json.dumps(row.get(k)) for k in fieldnames})


def export_results(results: dict, output_dir: Path | str | None = None) -> dict[str, Path]:
    """Write results.json and CSV tables; return the written paths."""
    output_dir = Path(output_dir or results_dir())
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": output_dir / "results.json",
        "summary_csv": output_dir / "summary.csv",
        "classification_csv": output_dir / "classification_per_category.csv",
        "confusion_csv": output_dir / "confusion_matrix.csv",
        "scenarios_csv": output_dir / "scenarios.csv",
    }
    paths["json"].write_text(json.dumps(results, indent=2), encoding="utf-8")
    _write_csv(paths["summary_csv"], ["section", "metric", "value"], summary_rows(results))

    classification = results["rule_based"]["classification"]
    _write_csv(
        paths["classification_csv"],
        ["category", "precision", "recall", "f1", "support", "predicted"],
        [{"category": c, **m} for c, m in classification["per_category"].items()],
    )
    labels = classification["labels"]
    _write_csv(
        paths["confusion_csv"],
        ["expected \\ predicted", *labels],
        [{"expected \\ predicted": row, **classification["confusion_matrix"][row]}
         for row in labels],
    )

    detection = {r["id"]: r for r in results["rule_based"]["detection"]["scenarios"]}
    classified = {r["id"]: r for r in classification["scenarios"]}
    retrieval = results["rule_based"]["retrieval"]
    retrieved = {
        r["id"]: r for r in retrieval.get("scenarios", {}).get("pipeline", [])
    } if retrieval.get("status") == "completed" else {}
    k_values = results["metadata"]["k_values"]
    llm_rows = {r["id"]: r for r in results["llm"].get("scenarios", [])}
    scenario_rows = []
    for sid, row in detection.items():
        c = classified.get(sid, {})
        r = retrieved.get(sid, {})
        l = llm_rows.get(sid, {})
        scenario_rows.append({
            "id": sid,
            "expected_incident": row["expected_incident"],
            "detected": row["detected"],
            "signals": row["signals"],
            "expected_category": c.get("expected_category"),
            "predicted_category": c.get("predicted_category"),
            "strict_correct": c.get("strict_correct"),
            "lenient_correct": c.get("lenient_correct"),
            "expected_ambiguous": c.get("expected_ambiguous"),
            "flagged_ambiguous": c.get("flagged_ambiguous"),
            **{f"retrieval_precision@{k}": r.get(f"precision@{k}") for k in k_values},
            **{f"retrieval_recall@{k}": r.get(f"recall@{k}") for k in k_values},
            "llm_status": l.get("status"),
            "root_cause_match_rank": (l.get("root_cause") or {}).get("match_rank"),
        })
    _write_csv(
        paths["scenarios_csv"],
        ["id", "expected_incident", "detected", "signals", "expected_category",
         "predicted_category", "strict_correct", "lenient_correct",
         "expected_ambiguous", "flagged_ambiguous",
         *[f"retrieval_precision@{k}" for k in k_values],
         *[f"retrieval_recall@{k}" for k in k_values],
         "llm_status", "root_cause_match_rank"],
        scenario_rows,
    )
    return paths


def load_results(output_dir: Path | str | None = None) -> dict | None:
    """Load the last exported results, or ``None`` if none exist."""
    path = Path(output_dir or results_dir()) / "results.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
