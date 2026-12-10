
import os
import json
from typing import TypedDict

from dotenv import load_dotenv
from groq import Groq
from langgraph.graph import StateGraph, START, END

from incident_copilot.config import DEFAULT_GROQ_MODEL
from incident_copilot.incident_classifier import classify_incident
from incident_copilot.technical_classifier import classify_technical
from incident_copilot.evidence_retriever import retrieve_evidence


load_dotenv()


SYSTEM_INSTRUCTIONS = """
You are an AI Incident Response Copilot.

Investigate incidents using current logs, runbooks,
historical incidents, and deterministic classification.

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
- Identify missing evidence.
- Respect the deterministic classification.
- incident_classification describes evidence provenance (simulated or not);
  technical_classification describes the failure category. They are
  independent: a simulated failure still has a technical category.
- Use the rule-based technical_classification as a starting signal, not proof.
  If its confidence is low or it is ambiguous, say so in limitations.
- Treat reason=simulated_failure as intentional failure injection.
- Never recommend automatic production changes.
- Never confirm a root cause without direct evidence.

Each possible_causes item MUST be a JSON object containing:
- hypothesis: string
- confidence: string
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


class InvestigationState(TypedDict, total=False):
    incident: dict
    current_logs: list[str]
    failure_injection_detected: bool
    classification: dict
    technical_classification: dict
    query: str
    retrieved_evidence: dict
    investigation_input: dict
    report: dict
    error: str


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


def retrieve_node(state: InvestigationState) -> dict:
    """Retrieve runbooks and historical incidents."""

    incident = state["incident"]

    query = " ".join([
        str(incident.get("title", "")),
        str(incident.get("service", "")),
        str(incident.get("description", "")),
        _category_hint(state.get("technical_classification")),
        " ".join(state["current_logs"]),
    ])

    evidence = retrieve_evidence(query=query, top_k=3)

    return {
        "query": query,
        "retrieved_evidence": evidence,
    }


def investigate_node(state: InvestigationState) -> dict:
    """Investigate using Groq and retrieved evidence."""

    api_key = os.getenv("GROQ_API_KEY")
    model = os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)

    if not api_key:
        raise RuntimeError("GROQ_API_KEY is missing.")

    incident = state["incident"]
    retrieved = state["retrieved_evidence"]

    investigation_input = {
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
        "current_log_evidence": state["current_logs"],
        "runbook_context": retrieved["runbooks"],
        "historical_incident_context": retrieved[
            "historical_incidents"
        ],
        "investigation_instruction": (
            "Respect the deterministic classification. "
            "Distinguish simulated and non-simulated evidence. "
            "Use historical incidents only as context. "
            "Do not confirm a root cause without direct evidence."
        ),
    }

    client = Groq(api_key=api_key)

    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "system",
                "content": SYSTEM_INSTRUCTIONS,
            },
            {
                "role": "user",
                "content": (
                    "Investigate this incident and return JSON:\n"
                    + json.dumps(
                        investigation_input,
                        ensure_ascii=False,
                    )
                ),
            },
        ],
        response_format={"type": "json_object"},
        temperature=0.2,
    )

    response_text = response.choices[0].message.content

    if not response_text:
        raise RuntimeError("Groq returned an empty response.")

    try:
        investigation_report = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Groq returned invalid JSON.") from exc

    if not isinstance(investigation_report, dict):
        raise RuntimeError(
            "Groq investigation report must be a JSON object."
        )

    usage = response.usage

    investigation_report["model"] = model
    investigation_report["usage"] = {
        "prompt_tokens": usage.prompt_tokens if usage else 0,
        "completion_tokens": usage.completion_tokens if usage else 0,
        "total_tokens": usage.total_tokens if usage else 0,
    }

    return {
        "report": investigation_report,
        "investigation_input": investigation_input,
    }


def verify_node(state: InvestigationState) -> dict:
    """Validate and normalize the investigation report."""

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

    # Normalize possible causes for Streamlit compatibility.
    normalized_causes = []

    for cause in investigation_report["possible_causes"]:

        if isinstance(cause, str):
            cause = {
                "hypothesis": cause,
                "confidence": "Not assessed",
                "supporting_evidence": [],
                "missing_evidence": [],
            }

        elif isinstance(cause, dict):
            cause = dict(cause)

            if not isinstance(cause.get("hypothesis"), str):
                raise RuntimeError(
                    "Each possible cause must have a hypothesis string."
                )

            if not isinstance(cause.get("confidence"), str):
                cause["confidence"] = "Not assessed"

            cause.setdefault("supporting_evidence", [])
            cause.setdefault("missing_evidence", [])

        else:
            raise RuntimeError(
                "Each possible cause must be a string or JSON object."
            )

        # Validate evidence arrays.
        for field in [
            "supporting_evidence",
            "missing_evidence",
        ]:
            value = cause[field]

            if isinstance(value, str):
                cause[field] = [value]

            elif not isinstance(value, list):
                raise RuntimeError(
                    f"Possible cause {field} must be a list or string."
                )

        normalized_causes.append(cause)

    investigation_report["possible_causes"] = normalized_causes

    # Explain when safe defaults were applied.
    if missing_model_fields:
        investigation_report["limitations"].append(
            "The AI response omitted these fields: "
            + ", ".join(missing_model_fields)
            + ". Safe default values were applied."
        )

    retrieved = state["retrieved_evidence"]

    # Historical evidence alone must never establish a root cause.
    # Downgrade the AI's confirmation instead of crashing the workflow.
    if (
        retrieved["historical_incidents"]
        and investigation_report["root_cause_confirmed"]
    ):
        investigation_report["root_cause_confirmed"] = False

        investigation_report["limitations"].append(
            "Root cause confirmation was withheld because "
            "historical evidence was retrieved. Verify the "
            "cause against direct evidence from the current incident."
        )

    # Preserve deterministic classification.
    investigation_report["incident_classification"] = (
        state["classification"]
    )

    investigation_report["failure_injection_detected"] = (
        state["failure_injection_detected"]
    )

    technical = state.get("technical_classification")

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

    # Attach evidence sources.
    investigation_report["evidence_sources"] = {
        "current_logs": (
            ["Current incident stored evidence"]
            if state["current_logs"] else []
        ),
        "runbooks": retrieved["runbooks"],
        "historical_incidents": retrieved[
            "historical_incidents"
        ],
    }

    return {"report": investigation_report}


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
