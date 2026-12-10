"""Streamlit rendering for classification and investigation reports.

Kept separate from ``app.py`` so the dashboard script stays readable. The
functions only render; they never change incident data. They are designed to
be called inside an ``st.expander`` (no nested expanders are used).
"""

from __future__ import annotations

import streamlit as st

GROUNDING_LABELS = {
    "log_supported": "Supported by current logs",
    "context_only": "Runbook/historical context only",
    "unsupported": "No supporting evidence",
}
FACT_GROUNDING_LABELS = {
    "current_logs": "current logs",
    "retrieved_context": "retrieved context only",
}


def render_technical_classification(technical: dict) -> None:
    """Show the deterministic technical classification and its evidence."""
    category = technical.get("category") or technical.get(
        "primary_category", "unknown"
    )
    st.markdown(
        f"**Technical classification (rule-based):** `{category}`"
    )

    col1, col2, col3 = st.columns(3)
    col1.metric("Affected service", technical.get("affected_service", "unknown"))
    col2.metric("Category severity", technical.get("severity", "Unknown"))
    col3.metric(
        "Rule confidence",
        f"{technical.get('confidence', 'none')} "
        f"({technical.get('confidence_score', 0):.2f})",
    )

    if technical.get("ambiguous"):
        st.warning("Evidence matches several categories; treat as ambiguous.")

    if technical.get("affected_dependencies"):
        st.write(
            "**Affected dependencies:** "
            + ", ".join(technical["affected_dependencies"])
        )

    if technical.get("symptoms"):
        st.write(
            "**Symptoms:** "
            + ", ".join(
                f"{item['symptom']} ({item['count']})"
                for item in technical["symptoms"]
            )
        )

    st.caption(technical.get("explanation", ""))
    st.caption(
        "Confidence is a rule-based heuristic, not a calibrated probability."
    )

    evidence = technical.get("supporting_evidence", [])

    if evidence:
        st.markdown("**Supporting evidence for this category**")
        for line in evidence:
            st.code(line, language="text")


def _evidence_lookup(report: dict) -> dict[str, dict]:
    """Map citation ids to displayable evidence."""
    sources = report.get("evidence_sources", {})
    lookup: dict[str, dict] = {}
    for item in sources.get("current_logs", []):
        if isinstance(item, dict):
            lookup[item["citation_id"]] = {
                "label": "Current log", "text": item.get("line", "")
            }
    for key, label in (("runbooks", "Runbook"), ("historical_incidents", "Historical incident")):
        for item in sources.get(key, []):
            if isinstance(item, dict) and item.get("citation_id"):
                lookup[item["citation_id"]] = {
                    "label": f"{label}: {_source_label(item)}",
                    "text": item.get("excerpt", ""),
                }
    return lookup


def _source_label(item: dict) -> str:
    parts = [str(item.get("source", "unknown"))]
    if item.get("incident_id"):
        parts.append(str(item["incident_id"]))
    if item.get("section"):
        parts.append(f"section '{item['section']}'")
    if item.get("chunk_index") is not None:
        parts.append(f"chunk {item['chunk_index']}")
    return ", ".join(parts)


def _render_citations(ids: list[str], lookup: dict[str, dict]) -> None:
    for citation in ids:
        entry = lookup.get(citation)
        if not entry:
            st.caption(f"`{citation}` (not found in evidence sources)")
            continue
        st.caption(f"`{citation}` — {entry['label']}")
        if entry["text"]:
            st.code(entry["text"], language="text")


def _render_facts(report: dict, lookup: dict[str, dict]) -> None:
    st.markdown("### Observed Facts (grounded in evidence)")
    facts = report.get("observed_facts", [])
    if not facts:
        st.info("No evidence-grounded facts were reported.")
    for fact in facts:
        if not isinstance(fact, dict):  # reports created before grounding
            st.write(f"- {fact}")
            continue
        grounding = FACT_GROUNDING_LABELS.get(fact.get("grounding"), "")
        method = (
            " (matched by word overlap)"
            if fact.get("grounding_method") == "lexical_match"
            else ""
        )
        st.write(
            f"- {fact['statement']} "
            f"[{', '.join(fact.get('evidence_ids', []))}] — {grounding}{method}"
        )
        _render_citations(fact.get("evidence_ids", []), lookup)

    unsupported = report.get("unsupported_claims", [])
    if unsupported:
        st.markdown("**Claims excluded for lack of evidence**")
        for claim in unsupported:
            st.write(f"- ~~{claim['statement']}~~ — {claim['reason']}")


def _render_rule_based(report: dict, lookup: dict[str, dict]) -> None:
    causes = report.get("rule_based_causes", [])
    if not causes:
        return
    st.markdown("### Rule-Based Candidate Causes (deterministic)")
    for cause in causes:
        st.write(
            f"- **{cause['category']}** (rank {cause['rank']}, "
            f"{cause['match_count']} matching line(s), confidence: "
            f"{cause['confidence']}) — {cause['description']}"
        )
        _render_citations(cause.get("evidence_ids", [])[:3], lookup)


def _render_hypotheses(report: dict, lookup: dict[str, dict]) -> None:
    st.markdown("### AI-Generated Hypotheses")
    st.caption(
        "Produced by the LLM. Confidence is capped by the system when a "
        "hypothesis is not supported by current-log evidence."
    )
    hypotheses = report.get("possible_causes", [])
    if not hypotheses:
        st.info("The AI did not identify any possible causes.")
        return

    for index, cause in enumerate(hypotheses, start=1):
        st.markdown(f"#### Hypothesis {index}: {cause['hypothesis']}")
        grounding = cause.get("grounding")
        label = GROUNDING_LABELS.get(grounding, "Not assessed")
        confidence = cause.get("confidence", "Not assessed")
        model_confidence = cause.get("model_confidence")
        adjusted = (
            f" (model said: {model_confidence})"
            if model_confidence and str(model_confidence) != confidence
            else ""
        )
        col1, col2 = st.columns(2)
        col1.write(f"**Confidence:** {confidence}{adjusted}")
        if grounding == "log_supported":
            col2.success(label)
        elif grounding:
            col2.warning(label)

        if cause.get("evidence_ids"):
            st.markdown("**Cited evidence**")
            _render_citations(cause["evidence_ids"], lookup)

        if cause.get("supporting_evidence"):
            st.markdown("**Supporting evidence (model's words)**")
            for evidence in cause["supporting_evidence"]:
                st.write(f"- {evidence}")

        if cause.get("missing_evidence"):
            st.markdown("**Missing evidence**")
            for evidence in cause["missing_evidence"]:
                st.write(f"- {evidence}")

        if cause.get("invalid_evidence_ids"):
            st.caption(
                "Ignored invalid citations: "
                + ", ".join(cause["invalid_evidence_ids"])
            )
        st.divider()


def _render_root_cause(report: dict) -> None:
    st.markdown("### Root Cause Assessment")
    verification = report.get("root_cause_verification") or {}
    if report.get("root_cause_confirmed"):
        st.success(
            "Root cause confirmed by a high-confidence hypothesis citing "
            "current-log evidence. Verify before acting."
        )
    else:
        st.warning("Root cause is not confirmed. Further investigation is required.")
    for reason in verification.get("reasons", []):
        st.caption(reason)


def _render_sources(report: dict) -> None:
    st.markdown("### Evidence Sources")
    sources = report.get("evidence_sources", {})

    retrieval = report.get("retrieval") or {}
    filters = {k: v for k, v in (retrieval.get("filters") or {}).items() if v}
    if retrieval:
        st.caption(
            "Retrieval filters: "
            + (", ".join(f"{k}={v}" for k, v in filters.items()) or "none")
            + (
                f" | filtered out: {retrieval.get('filtered_out', 0)}"
                if retrieval.get("filtered_out")
                else ""
            )
        )

    st.markdown(
        f"**Current incident logs:** {len(sources.get('current_logs', []))} line(s) "
        "cited as `LOG-n`"
    )

    for key, title in (("runbooks", "Runbooks"), ("historical_incidents", "Historical incidents")):
        st.markdown(f"**{title}**")
        items = sources.get(key, [])
        if not items:
            st.write("- None retrieved")
        for item in items:
            if not isinstance(item, dict):
                st.write(f"- {item}")
                continue
            relevance = item.get("relevance_score")
            st.write(
                f"- `{item.get('citation_id', '?')}` {_source_label(item)}"
                + (f" — relevance {relevance:.2f}" if isinstance(relevance, (int, float)) else "")
            )


def render_investigation_report(report: dict) -> None:
    """Render a verified investigation report (AI or fallback)."""
    llm = report.get("llm") or {}
    lookup = _evidence_lookup(report)

    st.markdown("## AI Investigation Report")

    if llm.get("status") == "unavailable":
        st.error(
            "The LLM was unavailable; this report contains deterministic "
            f"findings only. Reason: {llm.get('error', 'unknown')}"
        )

    st.markdown("### Incident Summary")
    st.write(report.get("incident_summary", ""))

    _render_facts(report, lookup)
    _render_rule_based(report, lookup)
    _render_hypotheses(report, lookup)

    technical = report.get("technical_classification")
    if technical:
        st.markdown("### Technical Classification")
        render_technical_classification(technical)

    st.markdown("### Recommended Diagnostic Checks")
    for check in report.get("recommended_checks", []):
        st.write(f"- {check}")

    _render_root_cause(report)

    missing = report.get("missing_evidence", [])
    if missing:
        st.markdown("### Missing Evidence")
        for item in missing:
            origin = "AI" if item.get("origin") == "ai_generated" else "system"
            st.write(f"- {item['item']} _(identified by {origin})_")

    st.markdown("### Investigation Limitations")
    for limitation in report.get("limitations", []):
        st.write(f"- {limitation}")
    for limitation in report.get("system_limitations", []):
        st.write(f"- {limitation} _(system check)_")

    _render_sources(report)

    st.divider()
    usage = report.get("usage") or {}
    st.caption(
        f"Model: {report.get('model') or 'none'} | "
        f"Tokens used: {usage.get('total_tokens', 'n/a')} | "
        f"LLM status: {llm.get('status', 'unknown')}"
        + (f" | attempts: {llm['attempts']}" if llm.get("attempts") else "")
    )
