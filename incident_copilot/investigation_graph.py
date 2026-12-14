"""LangGraph incident investigation: classify -> retrieve -> investigate -> verify.

The LLM never has the last word. ``verify_node`` deterministically:

* validates the report structure (original contract, unchanged);
* grounds observed facts and hypotheses in cited evidence
  (see :mod:`incident_copilot.grounding`);
* separates observed facts, rule-based candidate causes and AI hypotheses;
* withholds root-cause confirmation unless a high-confidence hypothesis cites
  current-log evidence and no historical incident was retrieved;
* lists missing evidence and system-detected limitations.

LLM failures raise typed :class:`InvestigationError` subclasses (all
``RuntimeError``); :func:`build_fallback_report` produces a clearly-labelled
deterministic report when the LLM cannot be used.
"""

import inspect
import json
import os
import time
from typing import TypedDict

import groq
from dotenv import load_dotenv
from groq import Groq
from langgraph.graph import StateGraph, START, END

from incident_copilot import grounding
from incident_copilot.config import DEFAULT_GROQ_MODEL
from incident_copilot.incident_classifier import classify_incident
from incident_copilot.technical_classifier import classify_technical
from incident_copilot.evidence_retriever import (
    build_retrieval_query,
    normalize_log_message,
    retrieve_evidence,
)


load_dotenv()


SYSTEM_INSTRUCTIONS = """
You are an AI Incident Response Copilot.

Investigate incidents using current logs, runbooks,
historical incidents, and deterministic classification.

Every evidence item you receive has a citation id:
- LOG-n: a line from the current incident logs (primary evidence)
- RB-n: a runbook excerpt (guidance, not proof)
- HI-n: a historical incident excerpt (context, not proof)

Rules:
- observed_facts must always be a JSON array.
- possible_causes must always be a JSON array.
- recommended_checks must always be a JSON array.
- limitations must always be a JSON array.
- Even when there is only one item, return an array.
- Return an empty array when there are no items.
- Separate observed facts from possible causes.
- Current logs are primary evidence.
- Runbooks provide guidance, not proof.
- Historical incidents provide context, not proof.
- Every observed fact MUST cite the LOG ids it is based on.
  Do not state facts that no LOG line shows.
- Cite only ids that appear in the input. Never invent ids.
- Identify missing evidence.
- Respect the deterministic classification.
- incident_classification describes evidence provenance (simulated or not);
  technical_classification describes the failure category. They are
  independent: a simulated failure still has a technical category.
- Use the rule-based technical_classification as a starting signal, not proof.
  If its confidence is low or it is ambiguous, say so in limitations.
- Treat reason=simulated_failure as intentional failure injection.
- Never recommend automatic production changes.
- Never confirm a root cause without direct evidence from LOG lines.
- A historical incident can never confirm the current root cause.

Each observed_facts item MUST be a JSON object containing:
- statement: string
- evidence_ids: JSON array of LOG ids

Each possible_causes item MUST be a JSON object containing:
- hypothesis: string
- confidence: "High", "Medium", "Low" or "Not assessed"
- evidence_ids: JSON array of cited ids (LOG, RB or HI)
- supporting_evidence: JSON array
- missing_evidence: JSON array

Never invent supporting evidence or confidence.
Use "Not assessed" when confidence cannot be established.

Always return all required fields.
Never omit a field.

Return this JSON structure:

{
    "incident_summary": "Incident summary",
    "observed_facts": [],
    "possible_causes": [],
    "recommended_checks": [],
    "root_cause_confirmed": false,
    "limitations": []
}

root_cause_confirmed must always be a boolean.
Use empty arrays when no findings are available.
"""

DEFAULT_LLM_MAX_ATTEMPTS = 2
DEFAULT_LLM_TIMEOUT_SECONDS = 30.0
DEFAULT_LLM_RETRY_BACKOFF_SECONDS = 1.0
# Incidents keep merging evidence (up to IRC_MAX_EVIDENCE_LINES, default 50).
# Sending all of it can exceed the model's request limit: during testing, a
# 50-line incident was rejected by Groq's on_demand tier for
# openai/gpt-oss-20b (8000 tokens per minute) with HTTP 413.
DEFAULT_LLM_MAX_LOG_LINES = 20
RETRIEVAL_TOP_K = 3

# Transient transport errors worth retrying.
RETRYABLE_API_ERRORS = (
    groq.APITimeoutError,
    groq.APIConnectionError,
    groq.RateLimitError,
    groq.InternalServerError,
)


class InvestigationError(RuntimeError):
    """Base class for investigation failures shown to engineers."""


class MissingAPIKeyError(InvestigationError):
    """The Groq API key is not configured."""


class LLMUnavailableError(InvestigationError):
    """The LLM could not be reached (timeouts, connection, auth, rate limit)."""


class LLMResponseError(InvestigationError):
    """The LLM responded, but not with a usable JSON report."""


class InvestigationState(TypedDict, total=False):
    incident: dict
    current_logs: list[str]
    omitted_log_lines: int
    failure_injection_detected: bool
    classification: dict
    technical_classification: dict
    query: str
    retrieved_evidence: dict
    retrieval_error: str
    investigation_input: dict
    report: dict
    error: str


def _env_number(name: str, default: float, minimum: float, cast=float):
    """Read a numeric setting through ``os.getenv`` (mockable in tests)."""
    raw = os.getenv(name, None)
    if raw is None or not str(raw).strip():
        return cast(default)
    try:
        value = cast(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def limit_log_lines(lines: list[str]) -> tuple[list[str], int]:
    """Keep the most recent ``IRC_LLM_MAX_LOG_LINES`` lines.

    Stored evidence is in time order, so the tail is the newest. Returns
    ``(kept, omitted_count)``; the omission is reported as a system
    limitation rather than hidden.
    """
    limit = int(_env_number(
        "IRC_LLM_MAX_LOG_LINES", DEFAULT_LLM_MAX_LOG_LINES, 1, int
    ))
    if len(lines) <= limit:
        return list(lines), 0
    return list(lines[-limit:]), len(lines) - limit


def _describe_api_error(exc: Exception) -> str:
    """Engineer-facing message for a non-retryable Groq API error."""
    status = getattr(exc, "status_code", None)
    if status == 413:
        return (
            "Groq rejected the request as too large for the model's token "
            "limit (HTTP 413). Lower IRC_LLM_MAX_LOG_LINES."
        )
    detail = f", HTTP {status}" if status else ""
    return f"Groq request failed ({type(exc).__name__}{detail})."


def _empty_retrieval(query: str = "") -> dict:
    return {"query": query, "runbooks": [], "historical_incidents": []}


# --------------------------------------------------------------------------
# Nodes
# --------------------------------------------------------------------------


def classify_node(state: InvestigationState) -> dict:
    """Classify current incident evidence."""

    logs = state["current_logs"]

    classification = classify_incident(logs)
    technical_classification = classify_technical(logs)

    failure_injection = any(
        "reason=simulated_failure" in line.lower()
        for line in logs
    )

    return {
        "classification": classification,
        "technical_classification": technical_classification,
        "failure_injection_detected": failure_injection,
    }


def _category_hint(technical_classification: dict | None) -> str:
    """Turn the technical category into retrieval-friendly words."""
    if not technical_classification:
        return ""
    category = technical_classification.get("category", "unknown")
    if category == "unknown":
        return ""
    return category.replace("_", " ")


def _call_retriever(query: str, top_k: int, **filters) -> dict:
    """Call ``retrieve_evidence`` passing only the filters it supports.

    Keeps custom or test retrievers with the original
    ``(query, top_k)`` signature working.
    """
    parameters = inspect.signature(retrieve_evidence).parameters
    accepts_kwargs = any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )
    supported = {
        key: value
        for key, value in filters.items()
        if accepts_kwargs or key in parameters
    }
    return retrieve_evidence(query=query, top_k=top_k, **supported)


def retrieve_node(state: InvestigationState) -> dict:
    """Retrieve runbooks and historical incidents.

    Retrieval failures do not abort the investigation; they are recorded and
    reported as limitations.
    """

    incident = state["incident"]
    technical = state.get("technical_classification")

    query = build_retrieval_query(incident, state["current_logs"], technical)
    if not query:
        query = _category_hint(technical) or "incident investigation"

    try:
        evidence = _call_retriever(
            query,
            RETRIEVAL_TOP_K,
            category=(technical or {}).get("category"),
            service=incident.get("service"),
        )
    except Exception as exc:  # noqa: BLE001 - any store failure is non-fatal
        return {
            "query": query,
            "retrieved_evidence": _empty_retrieval(query),
            "retrieval_error": f"{type(exc).__name__}: {exc}",
        }

    return {
        "query": query,
        "retrieved_evidence": evidence,
    }


def _context_items(catalog: list[dict], kind: str) -> list[dict]:
    """Present retrieved items of one kind to the LLM with citation ids."""
    entries = [entry for entry in catalog if entry["kind"] == kind]
    return [
        {
            "id": entry["id"],
            "source": entry["source"],
            "section": entry.get("section"),
            "incident_id": entry.get("incident_id"),
            "content": entry["text"],
        }
        for entry in entries
    ]


def _is_json_validation_failure(exc: Exception) -> bool:
    """True for Groq's 400 ``json_validate_failed`` (model output not JSON)."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    return isinstance(body, dict) and body.get("code") == "json_validate_failed"


def _request_report(client, model: str, investigation_input: dict) -> tuple[dict, object, int]:
    """Call Groq with retries; return (report, response, attempts)."""
    max_attempts = int(_env_number(
        "IRC_LLM_MAX_ATTEMPTS", DEFAULT_LLM_MAX_ATTEMPTS, 1, int
    ))
    timeout = _env_number(
        "IRC_LLM_TIMEOUT_SECONDS", DEFAULT_LLM_TIMEOUT_SECONDS, 1
    )
    backoff = _env_number(
        "IRC_LLM_RETRY_BACKOFF_SECONDS", DEFAULT_LLM_RETRY_BACKOFF_SECONDS, 0
    )

    messages = [
        {"role": "system", "content": SYSTEM_INSTRUCTIONS},
        {
            "role": "user",
            "content": (
                "Investigate this incident and return JSON:\n"
                + json.dumps(investigation_input, ensure_ascii=False)
            ),
        },
    ]

    last_error: InvestigationError | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.2,
                timeout=timeout,
            )
        except RETRYABLE_API_ERRORS as exc:
            last_error = LLMUnavailableError(
                f"Groq request failed ({type(exc).__name__}) after "
                f"{attempt} attempt(s)."
            )
            if attempt < max_attempts and backoff:
                time.sleep(backoff * attempt)
            continue
        except groq.AuthenticationError as exc:
            raise LLMUnavailableError(
                "Groq rejected the API key. Check GROQ_API_KEY."
            ) from exc
        except groq.BadRequestError as exc:
            # In JSON mode Groq validates the model's output server-side and
            # answers 400 json_validate_failed when it is not valid JSON.
            # That is a malformed response, retried like local invalid JSON.
            if not _is_json_validation_failure(exc):
                raise LLMUnavailableError(_describe_api_error(exc)) from exc
            last_error = LLMResponseError("Groq returned invalid JSON.")
            continue
        except groq.APIError as exc:
            raise LLMUnavailableError(_describe_api_error(exc)) from exc

        response_text = response.choices[0].message.content

        if not response_text:
            last_error = LLMResponseError("Groq returned an empty response.")
            continue

        try:
            report = json.loads(response_text)
        except json.JSONDecodeError:
            last_error = LLMResponseError("Groq returned invalid JSON.")
            continue

        if not isinstance(report, dict):
            last_error = LLMResponseError(
                "Groq investigation report must be a JSON object."
            )
            continue

        return report, response, attempt

    assert last_error is not None
    raise last_error


def build_investigation_input(state: InvestigationState) -> dict:
    """Build the citation-labelled LLM input from classified, retrieved state.

    Shared by :func:`investigate_node` and the offline evaluation harness,
    so mocked responses are processed exactly like live ones.
    """
    incident = state["incident"]
    retrieved = state.get("retrieved_evidence") or _empty_retrieval()
    catalog = grounding.build_evidence_catalog(state["current_logs"], retrieved)

    return {
        "current_incident": {
            "title": incident.get("title", "Untitled incident"),
            "service": incident.get("service", "Unknown service"),
            "description": incident.get("description", ""),
            "severity": incident.get("severity", "Unknown"),
        },
        "incident_classification": state["classification"],
        "technical_classification": state.get(
            "technical_classification", {}
        ),
        "failure_injection_detected": state[
            "failure_injection_detected"
        ],
        "current_log_evidence": [
            {"id": entry["id"], "line": entry["text"]}
            for entry in catalog if entry["kind"] == grounding.KIND_LOG
        ],
        "runbook_context": _context_items(catalog, grounding.KIND_RUNBOOK),
        "historical_incident_context": _context_items(
            catalog, grounding.KIND_HISTORICAL
        ),
        "investigation_instruction": (
            "Respect the deterministic classification. "
            "Distinguish simulated and non-simulated evidence. "
            "Use historical incidents only as context. "
            "Cite evidence ids for every fact and hypothesis. "
            "Do not confirm a root cause without direct evidence."
        ),
    }


def investigate_node(state: InvestigationState) -> dict:
    """Investigate using Groq and retrieved evidence."""

    api_key = os.getenv("GROQ_API_KEY")
    model = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)

    if not api_key:
        raise MissingAPIKeyError("GROQ_API_KEY is missing.")

    investigation_input = build_investigation_input(state)

    client = Groq(api_key=api_key)

    investigation_report, response, attempts = _request_report(
        client, model, investigation_input
    )

    usage = response.usage

    investigation_report["model"] = model
    investigation_report["usage"] = {
        "prompt_tokens": usage.prompt_tokens if usage else 0,
        "completion_tokens": usage.completion_tokens if usage else 0,
        "total_tokens": usage.total_tokens if usage else 0,
    }
    investigation_report["llm"] = {
        "status": "completed",
        "model": model,
        "attempts": attempts,
    }

    return {
        "report": investigation_report,
        "investigation_input": investigation_input,
    }


def _system_limitations(
    state: InvestigationState,
    catalog: list[dict],
    retrieved: dict,
    unsupported: list[dict],
    hypotheses: list[dict],
) -> list[str]:
    """Limitations detected by the system rather than stated by the model."""
    notes: list[str] = []
    if not state.get("current_logs"):
        notes.append("No current log evidence was available; findings cannot be grounded.")
    if state.get("omitted_log_lines"):
        kept = len(state.get("current_logs") or [])
        notes.append(
            f"Only the {kept} most recent of {kept + state['omitted_log_lines']} "
            "stored log lines were analysed (IRC_LLM_MAX_LOG_LINES)."
        )
    if state.get("retrieval_error"):
        notes.append(
            "Knowledge retrieval failed "
            f"({state['retrieval_error']}); no runbook or historical context was used."
        )
    elif not retrieved.get("runbooks") and not retrieved.get("historical_incidents"):
        notes.append("No relevant runbook or historical incident was retrieved.")
    elif not retrieved.get("runbooks"):
        notes.append("No relevant runbook was retrieved.")
    if retrieved.get("category_unknown"):
        notes.append(
            "The failure category is unknown, so historical incidents were not "
            "retrieved and any runbook shown is general guidance, not matched "
            "to this failure."
        )
    for source_type in retrieved.get("filters_relaxed", []) or []:
        notes.append(
            f"No {source_type.replace('_', ' ')} matched the incident's "
            "category/service tags; unfiltered results were used."
        )
    if unsupported:
        notes.append(
            f"{len(unsupported)} model claim(s) had no valid supporting "
            "evidence and were excluded from observed facts."
        )
    invalid = sorted({
        i
        for h in hypotheses
        for i in h.get("invalid_evidence_ids", [])
    })
    if invalid:
        notes.append(
            "The model cited evidence ids that do not exist: "
            + ", ".join(invalid)
            + "."
        )
    weak = [h for h in hypotheses if h["grounding"] != grounding.GROUNDING_LOG]
    if weak:
        notes.append(
            f"{len(weak)} hypothesis(es) are not supported by current-log "
            "evidence; their confidence was capped at Low."
        )
    if state.get("failure_injection_detected"):
        notes.append(
            "Evidence contains intentional simulated failures "
            "(reason=simulated_failure)."
        )
    notes.append(
        "Hypotheses are AI-generated and must be verified by an engineer."
    )
    return notes


def _attribution(entry: dict) -> dict:
    """Source reference shown to engineers for a catalog entry."""
    return {
        "citation_id": entry["id"],
        "source": entry["source"],
        "title": entry.get("title"),
        "section": entry.get("section"),
        "incident_id": entry.get("incident_id"),
        "chunk_index": entry.get("chunk_index"),
        "relevance_score": entry.get("relevance_score"),
        "excerpt": entry["text"][:300],
    }


def verify_node(state: InvestigationState) -> dict:
    """Validate, ground and normalize the investigation report."""

    investigation_report = state["report"]

    if not isinstance(investigation_report, dict):
        raise RuntimeError(
            "Groq investigation report must be a JSON object."
        )

    # Apply safe defaults for fields omitted by the LLM.
    missing_model_fields = []

    defaults = {
        "recommended_checks": [],
        "root_cause_confirmed": False,
        "limitations": [],
    }

    for field, default_value in defaults.items():
        if field not in investigation_report:
            investigation_report[field] = default_value
            missing_model_fields.append(field)

    # Essential fields must still be present.
    required_keys = {
        "incident_summary",
        "observed_facts",
        "possible_causes",
        "recommended_checks",
        "root_cause_confirmed",
        "limitations",
    }

    missing = required_keys - investigation_report.keys()

    if missing:
        raise RuntimeError(
            f"Missing report fields: {sorted(missing)}"
        )

    if not isinstance(investigation_report["incident_summary"], str):
        raise RuntimeError("incident_summary must be a string.")

    if not isinstance(
        investigation_report["root_cause_confirmed"], bool
    ):
        raise RuntimeError(
            "root_cause_confirmed must be a boolean."
        )

    # Normalize report fields into lists.
    for field in [
        "observed_facts",
        "possible_causes",
        "recommended_checks",
        "limitations",
    ]:
        value = investigation_report[field]

        if isinstance(value, str):
            investigation_report[field] = [value]

        elif not isinstance(value, list):
            raise RuntimeError(
                f"{field} must be a list or string. "
                f"Received: {repr(value)}"
            )

    retrieved = state.get("retrieved_evidence") or _empty_retrieval()
    current_logs = state.get("current_logs") or []
    catalog = grounding.build_evidence_catalog(current_logs, retrieved)
    technical = state.get("technical_classification")

    # Ground hypotheses (also validates their structure).
    hypotheses = grounding.ground_hypotheses(
        investigation_report["possible_causes"], catalog
    )
    investigation_report["possible_causes"] = hypotheses

    # Ground observed facts; unsupported claims are separated out.
    facts, unsupported = grounding.ground_observed_facts(
        investigation_report["observed_facts"], catalog
    )
    investigation_report["observed_facts"] = facts
    investigation_report["unsupported_claims"] = unsupported

    investigation_report["rule_based_causes"] = grounding.rule_based_causes(
        technical, catalog
    )

    # Explain when safe defaults were applied.
    if missing_model_fields:
        investigation_report["limitations"].append(
            "The AI response omitted these fields: "
            + ", ".join(missing_model_fields)
            + ". Safe default values were applied."
        )

    # Historical evidence, unsupported claims, or a cause the deterministic
    # evidence does not establish must never be confirmed. Downgrade the AI's
    # confirmation instead of crashing the workflow.
    verification = grounding.verify_root_cause(
        investigation_report["root_cause_confirmed"],
        hypotheses,
        historical_retrieved=bool(retrieved.get("historical_incidents")),
        technical=technical or {},
    )
    investigation_report["root_cause_verification"] = verification

    if verification["model_claimed"] and not verification["confirmed"]:
        investigation_report["root_cause_confirmed"] = False
        investigation_report["limitations"].extend(verification["reasons"])

    # Preserve deterministic classification.
    investigation_report["incident_classification"] = (
        state["classification"]
    )

    investigation_report["failure_injection_detected"] = (
        state["failure_injection_detected"]
    )

    if technical:
        investigation_report["technical_classification"] = technical

        if technical.get("category") == "unknown":
            investigation_report["limitations"].append(
                "Rule-based technical classification could not identify "
                "a failure category; manual triage is required."
            )
        elif technical.get("ambiguous") or technical.get("confidence") == "low":
            investigation_report["limitations"].append(
                "Rule-based technical classification "
                f"'{technical.get('category')}' has low confidence or is "
                "ambiguous; confirm the failure category manually."
            )

    investigation_report["missing_evidence"] = grounding.detect_missing_evidence(
        technical, catalog, hypotheses
    )
    investigation_report["system_limitations"] = _system_limitations(
        state, catalog, retrieved, unsupported, hypotheses
    )

    # Attach evidence sources with citation ids and attribution.
    by_kind = {kind: [] for kind in grounding.ID_PREFIX}
    for entry in catalog:
        by_kind[entry["kind"]].append(entry)

    investigation_report["evidence_sources"] = {
        "current_logs": [
            {"citation_id": entry["id"], "line": entry["text"]}
            for entry in by_kind[grounding.KIND_LOG]
        ],
        "runbooks": [
            _attribution(entry) for entry in by_kind[grounding.KIND_RUNBOOK]
        ],
        "historical_incidents": [
            _attribution(entry) for entry in by_kind[grounding.KIND_HISTORICAL]
        ],
    }
    investigation_report["retrieval"] = {
        "query": state.get("query") or retrieved.get("query", ""),
        "filters": retrieved.get("filters", {}),
        "filters_relaxed": retrieved.get("filters_relaxed", []),
        "filtered_out": retrieved.get("filtered_out", 0),
        "error": state.get("retrieval_error"),
    }

    return {"report": investigation_report}


# --------------------------------------------------------------------------
# Deterministic fallback
# --------------------------------------------------------------------------


def build_fallback_report(state: InvestigationState, error: Exception) -> dict:
    """Produce a deterministic, clearly-labelled report without the LLM.

    ``state`` must already contain classification and retrieval results.
    Observed facts are built directly from log lines, so they are grounded
    by construction. No hypotheses are generated and no root cause is
    confirmed.
    """
    catalog = grounding.build_evidence_catalog(
        state.get("current_logs") or [], state.get("retrieved_evidence")
    )

    grouped: dict[str, list[str]] = {}
    for entry in catalog:
        if entry["kind"] == grounding.KIND_LOG:
            message = normalize_log_message(entry["text"]) or entry["text"]
            grouped.setdefault(message, []).append(entry["id"])

    facts = [
        {
            "statement": f"Logs show: {message} ({len(ids)} occurrence(s)).",
            "evidence_ids": ids,
        }
        for message, ids in grouped.items()
    ]

    checks = [
        f"Review {entry['source']}"
        + (f" - {entry['section']}" if entry.get("section") else "")
        + f" [{entry['id']}]"
        for entry in catalog
        if entry["kind"] == grounding.KIND_RUNBOOK
    ]

    report = {
        "incident_summary": (
            f"AI investigation unavailable ({error}). "
            "Showing deterministic findings only."
        ),
        "observed_facts": facts,
        "possible_causes": [],
        "recommended_checks": checks,
        "root_cause_confirmed": False,
        "limitations": [
            "No AI hypotheses were generated because the LLM was unavailable."
        ],
        "model": None,
        "usage": {},
        "llm": {
            "status": "unavailable",
            "error": str(error),
            "error_type": type(error).__name__,
        },
    }

    return verify_node({**state, "report": report})["report"]


def build_investigation_graph():
    """Build and compile the incident investigation graph."""

    workflow = StateGraph(InvestigationState)

    workflow.add_node("classify", classify_node)
    workflow.add_node("retrieve", retrieve_node)
    workflow.add_node("investigate", investigate_node)
    workflow.add_node("verify", verify_node)

    workflow.add_edge(START, "classify")
    workflow.add_edge("classify", "retrieve")
    workflow.add_edge("retrieve", "investigate")
    workflow.add_edge("investigate", "verify")
    workflow.add_edge("verify", END)

    return workflow.compile()


investigation_graph = build_investigation_graph()
