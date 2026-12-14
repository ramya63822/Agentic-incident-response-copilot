"""Dashboard-facing entry point for incident investigations."""

from incident_copilot import investigation_graph as graph_module
from incident_copilot.investigation_graph import investigation_graph


def _current_logs(incident: dict) -> list[str]:
    evidence_lines = incident.get("evidence", [])

    if isinstance(evidence_lines, str):
        evidence_lines = [evidence_lines]

    if not isinstance(evidence_lines, list):
        evidence_lines = []

    return [
        str(line)
        for line in evidence_lines
        if str(line).strip()
    ]


def investigate_incident(incident: dict, allow_fallback: bool = False) -> dict:
    """Run the incident investigation through LangGraph.

    When ``allow_fallback`` is true and the LLM cannot be used (missing API
    key, timeouts, malformed responses), a deterministic report built from
    classification, retrieval and log evidence is returned instead. Its
    ``llm.status`` is ``"unavailable"`` and it contains no AI hypotheses.
    Without ``allow_fallback`` the original behaviour (raise) is kept.
    """

    current_logs, omitted = graph_module.limit_log_lines(_current_logs(incident))
    initial_state = {
        "incident": incident,
        "current_logs": current_logs,
        "omitted_log_lines": omitted,
    }

    try:
        final_state = investigation_graph.invoke(initial_state)
    except graph_module.InvestigationError as error:
        if not allow_fallback:
            raise
        state = dict(initial_state)
        state.update(graph_module.classify_node(state))
        state.update(graph_module.retrieve_node(state))
        return graph_module.build_fallback_report(state, error)

    return final_state["report"]
