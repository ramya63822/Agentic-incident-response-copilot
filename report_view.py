"""Streamlit rendering for classification and investigation reports.

Kept separate from ``app.py`` so the dashboard script stays readable. The
functions only render; they never change incident data.

* :func:`render_investigation_report` - the report itself. It starts with the
  root-cause assessment, so uncertainty is read before any hypothesis.
* :func:`render_evidence_explorer` - every evidence source once, with the
  claims that cite it.

Log lines and model output are untrusted: use ``prose``/``escape``/``mono``
from ``ui_theme`` or ``st.code``, never HTML.
"""

from __future__ import annotations

import re

import streamlit as st

from ui_theme import (
    CONFIDENCE_TONES, badge, bullets, escape, field_grid, log_block, mono, prose,
)

GROUNDING_LABELS = {
    "log_supported": "Supported by current logs",
    "context_only": "Runbook/historical context only",
    "unsupported": "No supporting evidence",
}
FACT_GROUNDING_LABELS = {
    "current_logs": "current logs",
    "retrieved_context": "retrieved context only",
}


# Recommended checks have no fixed item schema, so the LLM returns plain
# strings or objects such as {"check": ..., "evidence_ids": [...]}.
CHECK_TEXT_KEYS = (
    "check", "statement", "description", "recommendation", "action", "step",
    "text", "title", "name",
)
CHECK_CITATION_KEYS = ("evidence_ids", "evidence_id", "citations")
CITATION_IN_TEXT = re.compile(r"\b(?:LOG|RB|HI)-\d+\b")


def _plain_text(value) -> str:
    """Readable single-line text for any JSON-like value ("" when empty)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        parts = ((_field_label(key), _plain_text(item)) for key, item in value.items())
        return "; ".join(f"{label}: {text}" for label, text in parts if text)
    if isinstance(value, (list, tuple, set)):
        return ", ".join(text for text in map(_plain_text, value) if text)
    return " ".join(str(value).split())


def _field_label(key) -> str:
    label = str(key).replace("_", " ").strip()
    return label[:1].upper() + label[1:]


def _citation_ids(value) -> list[str]:
    items = value if isinstance(value, (list, tuple, set)) else str(value or "").split(",")
    return [text for text in map(_plain_text, items) if text]


def format_check(check, known_ids=None) -> str:
    """Format one recommended check for display; "" when it has no content.

    Only builds display text: the report is never changed. Fields other than
    the main text are kept as "Label: value", so nothing the model returned
    is silently dropped. With ``known_ids``, citations that match no evidence
    source are marked instead of being shown as if they were valid.
    """
    if not isinstance(check, dict):
        return _plain_text(check)

    text_key = next(
        (
            key for key in CHECK_TEXT_KEYS
            if isinstance(check.get(key), str) and check[key].strip()
        ),
        None,
    )
    main = _plain_text(check[text_key]) if text_key else ""
    details = _plain_text({
        key: value for key, value in check.items()
        if key != text_key and key not in CHECK_CITATION_KEYS
    })
    text = f"{main} ({details})" if main and details else main or details
    if not text:
        return ""

    citations = []
    for key in CHECK_CITATION_KEYS:
        for citation in _citation_ids(check.get(key)):
            if f"[{citation}]" in text or citation in citations:
                continue
            citations.append(citation)
    if citations:
        text += " [" + ", ".join(
            citation if known_ids is None or citation in known_ids
            else f"{citation} (not found in evidence sources)"
            for citation in citations
        ) + "]"
    return text


CITATION_TONES = {"log": "blue", "runbooks": "violet", "historical_incidents": "gray"}
NOT_FOUND = "not found in evidence sources"


def _tags(ids, lookup: dict[str, dict]) -> str:
    """Citation ids as small labels; ids without a source are flagged."""
    return " ".join(
        badge(citation, CITATION_TONES[lookup[citation]["kind"]])
        if citation in lookup else badge(f"{citation} ({NOT_FOUND})", "red")
        for citation in _citation_ids(ids)
    )


def _render_checks(report: dict, lookup: dict[str, dict]) -> None:
    st.markdown("### Recommended Diagnostic Checks")
    checks = report.get("recommended_checks") or []
    if not isinstance(checks, (list, tuple)):
        checks = [checks]
    lines = [text for text in (format_check(check, lookup) for check in checks) if text]
    if not lines:
        st.info("No diagnostic checks were recommended.")
    bullets(map(prose, lines))


def render_technical_classification(technical: dict) -> None:
    """Show the deterministic technical classification and its evidence."""
    category = technical.get("category") or technical.get(
        "primary_category", "unknown"
    )
    st.markdown(
        f"**Technical classification (rule-based):** {mono(category)}"
    )

    field_grid([
        ("Affected service", mono(technical.get("affected_service", "unknown"))),
        ("Category severity", mono(technical.get("severity", "Unknown"))),
        ("Rule confidence", mono(
            f"{technical.get('confidence', 'none')} "
            f"({technical.get('confidence_score', 0):.2f})")),
    ])

    if technical.get("ambiguous"):
        st.warning("Evidence matches several categories; treat as ambiguous.")

    if technical.get("affected_dependencies"):
        st.write(
            "**Affected dependencies:** "
            + escape(", ".join(technical["affected_dependencies"]))
        )

    if technical.get("symptoms"):
        st.write(
            "**Symptoms:** "
            + ", ".join(
                f"{item['symptom']} ({item['count']})"
                for item in technical["symptoms"]
            )
        )

    st.caption(prose(technical.get("explanation", "")))
    st.caption(
        "Confidence is a rule-based heuristic, not a calibrated probability."
    )

    evidence = technical.get("supporting_evidence", [])

    if evidence:
        st.markdown("**Supporting evidence for this category**")
        log_block(evidence)


def _evidence_lookup(report: dict) -> dict[str, dict]:
    """Map citation ids to displayable evidence."""
    sources = report.get("evidence_sources", {})
    lookup: dict[str, dict] = {}
    for item in sources.get("current_logs", []):
        if isinstance(item, dict):
            lookup[item["citation_id"]] = {
                "kind": "log", "label": "Current log", "text": item.get("line", ""),
            }
    for key, label in (("runbooks", "Runbook"), ("historical_incidents", "Historical incident")):
        for item in sources.get(key, []):
            if isinstance(item, dict) and item.get("citation_id"):
                lookup[item["citation_id"]] = {
                    "kind": key,
                    "relevance": item.get("relevance_score"),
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


def _render_facts(report: dict, lookup: dict[str, dict]) -> None:
    st.markdown("### Observed Facts (grounded in evidence)")
    facts = report.get("observed_facts", [])
    if not facts:
        st.info("No evidence-grounded facts were reported.")
    lines = []
    for fact in facts:
        if not isinstance(fact, dict):  # reports created before grounding
            lines.append(prose(_plain_text(fact)))
            continue
        grounding = FACT_GROUNDING_LABELS.get(fact.get("grounding"), "")
        method = (
            " (matched by word overlap)"
            if fact.get("grounding_method") == "lexical_match"
            else ""
        )
        lines.append(
            f"{prose(_plain_text(fact['statement']))} "
            f"{_tags(fact.get('evidence_ids', []), lookup)} "
            f":gray[{grounding}{method}]"
        )
    bullets(lines)

    unsupported = report.get("unsupported_claims", [])
    if unsupported:
        st.markdown("**Claims excluded for lack of evidence**")
        bullets(
            f"~~{escape(_plain_text(claim['statement']))}~~ — {prose(claim['reason'])}"
            for claim in unsupported
        )


def _render_rule_based(report: dict, lookup: dict[str, dict]) -> None:
    causes = report.get("rule_based_causes", [])
    if not causes:
        return
    st.markdown("### Rule-Based Candidate Causes (deterministic)")
    bullets(
        f"**{cause['category']}** (rank {cause['rank']}, "
        f"{cause['match_count']} matching line(s), confidence: "
        f"{cause['confidence']}) — {prose(cause['description'])} "
        f"{_tags(cause.get('evidence_ids', []), lookup)}"
        for cause in causes
    )


def _render_source(citation: str, entry: dict, cited_by: list[str] | None = None) -> None:
    """One evidence source: id, origin, and the text stored in the report."""
    relevance = entry.get("relevance")
    st.markdown(
        f"{_tags([citation], {citation: entry})} **{escape(entry['label'])}**"
        + (f" :gray[relevance {relevance:.2f}]"
           if isinstance(relevance, (int, float)) else "")
        + (" :gray[· excerpt]" if entry["kind"] != "log" and entry["text"] else "")
    )
    if entry["text"]:
        log_block(entry["text"])
    if entry["kind"] == "historical_incidents":
        st.caption("Past incident: context only, never proof of the current cause.")
    if cited_by is not None:
        st.caption(
            "Cited by: " + ", ".join(cited_by) if cited_by
            else "Retrieved but not cited by any claim."
        )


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
        with st.container(border=True):
            _render_hypothesis(index, cause, lookup)


def _render_hypothesis(index: int, cause: dict, lookup: dict[str, dict]) -> None:
    st.markdown(f"#### Hypothesis {index}: {prose(_plain_text(cause['hypothesis']))}")
    grounding = cause.get("grounding")
    label = GROUNDING_LABELS.get(grounding, "Not assessed")
    confidence = cause.get("confidence", "Not assessed")
    model_confidence = cause.get("model_confidence")
    adjusted = (
        f" (model said: {escape(model_confidence)})"
        if model_confidence and str(model_confidence) != confidence
        else ""
    )
    confidence_col, grounding_col, evidence_col = st.columns(
        [1.1, 1.5, 1], vertical_alignment="center"
    )
    confidence_col.markdown(
        f"**Confidence:** "
        f"{badge(confidence, CONFIDENCE_TONES.get(confidence, 'gray'))}{adjusted}"
    )
    if grounding == "log_supported":
        grounding_col.success(label)
    elif grounding:
        grounding_col.warning(label)
    known = [c for c in cause.get("evidence_ids") or [] if c in lookup]
    if known:
        with evidence_col.popover("Read evidence", width="stretch"):
            for citation in known:
                _render_source(citation, lookup[citation])

    if cause.get("evidence_ids"):
        st.markdown(f"**Cited evidence** {_tags(cause['evidence_ids'], lookup)}")

    for field, title in (
        ("supporting_evidence", "Supporting evidence (model's words)"),
        ("missing_evidence", "Missing evidence"),
    ):
        items = [text for text in map(_plain_text, cause.get(field) or []) if text]
        if items:
            st.markdown(f"**{title}**")
            bullets(map(prose, items))

    if cause.get("invalid_evidence_ids"):
        st.caption(
            "Ignored invalid citations: "
            + escape(", ".join(map(str, cause["invalid_evidence_ids"])))
        )


def _render_root_cause(report: dict) -> None:
    st.markdown("### Root Cause Assessment")
    verification = report.get("root_cause_verification") or {}
    if report.get("root_cause_confirmed"):
        st.success(
            "Root cause confirmed by a high-confidence hypothesis citing "
            "current-log evidence. Verify before acting."
        )
    else:
        st.warning(
            "**Root cause is not confirmed.** Further investigation is required. "
            "Everything below is a hypothesis to check, not a conclusion."
        )
    for reason in verification.get("reasons", []):
        st.caption(prose(reason))


def _claims_by_citation(report: dict) -> dict[str, list[str]]:
    """Which facts, hypotheses, rules and checks cite each evidence id."""
    claims: dict[str, list[str]] = {}

    def add(ids, label: str) -> None:
        for citation in _citation_ids(ids):
            labels = claims.setdefault(citation, [])
            if label not in labels:
                labels.append(label)

    for number, fact in enumerate(report.get("observed_facts", []), start=1):
        if isinstance(fact, dict):
            add(fact.get("evidence_ids", []), f"Fact {number}")
    for cause in report.get("rule_based_causes", []):
        add(cause.get("evidence_ids", []), f"Rule: {cause['category']}")
    for number, cause in enumerate(report.get("possible_causes", []), start=1):
        add(cause.get("evidence_ids", []), f"Hypothesis {number}")
    checks = report.get("recommended_checks") or []
    for number, check in enumerate(
        checks if isinstance(checks, (list, tuple)) else [checks], start=1
    ):
        if isinstance(check, dict):
            for key in CHECK_CITATION_KEYS:
                add(check.get(key), f"Check {number}")
        add(CITATION_IN_TEXT.findall(format_check(check)), f"Check {number}")
    return claims


def _unknown_citations(report: dict, claims: dict, lookup: dict) -> list[str]:
    unknown = {citation for citation in claims if citation not in lookup}
    for field in ("observed_facts", "unsupported_claims", "possible_causes"):
        for item in report.get(field, []):
            if isinstance(item, dict):
                unknown.update(map(str, item.get("invalid_evidence_ids") or []))
    return sorted(unknown)


def render_evidence_explorer(report: dict, key: str = "report") -> None:
    """Validation summary, then each evidence source once with its citations."""
    lookup = _evidence_lookup(report)
    claims = _claims_by_citation(report)
    sources = report.get("evidence_sources", {})
    facts = [f for f in report.get("observed_facts", []) if isinstance(f, dict)]
    hypotheses = report.get("possible_causes", [])

    st.markdown("### Evidence Validation")
    st.caption(
        "Counts from the system's citation checks on this report. They show "
        "whether a claim points to real evidence, not whether it is correct."
    )
    tiles = st.columns(4)
    tiles[0].metric("Facts with evidence", len(facts))
    tiles[1].metric(
        "Hypotheses backed by logs",
        f"{sum(h.get('grounding') == 'log_supported' for h in hypotheses)}"
        f" of {len(hypotheses)}",
    )
    tiles[2].metric("Claims excluded", len(report.get("unsupported_claims", [])))
    unknown = _unknown_citations(report, claims, lookup)
    tiles[3].metric("Unknown citations", len(unknown))
    if unknown:
        st.warning(
            "Cited but not found in the evidence, so not counted as support: "
            + ", ".join(mono(citation) for citation in unknown)
        )
    if not report.get("root_cause_confirmed"):
        st.warning("**Root cause is not confirmed.** Sources support hypotheses only.")

    st.markdown("### Evidence Sources")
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

    groups = (
        ("log", "Current incident logs", "current_logs"),
        ("runbooks", "Runbooks", "runbooks"),
        ("historical_incidents", "Historical incidents", "historical_incidents"),
    )
    options = {"all": "All sources"} | {
        kind: f"{title} ({len(sources.get(field, []))})" for kind, title, field in groups
    }
    chosen = st.segmented_control(
        "Show", options=list(options), format_func=options.get, default="all",
        required=True, key=f"evidence_filter_{key}", label_visibility="collapsed",
    )
    for kind, title, field in groups:
        if chosen not in ("all", kind):
            continue
        st.markdown(f"**{title}**")
        items = sources.get(field, [])
        if not items:
            st.write("- None retrieved" if kind != "log" else "- None stored")
        for item in items:
            citation = item.get("citation_id") if isinstance(item, dict) else None
            if citation not in lookup:  # reports created before citation ids
                st.write(f"- {prose(_source_label(item) if isinstance(item, dict) else item)}")
                continue
            with st.container(border=True, gap="xsmall"):
                _render_source(citation, lookup[citation], claims.get(citation, []))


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

    _render_root_cause(report)

    st.markdown("### Incident Summary")
    st.write(prose(report.get("incident_summary", "")))

    _render_hypotheses(report, lookup)
    _render_facts(report, lookup)
    _render_rule_based(report, lookup)
    _render_checks(report, lookup)

    missing = report.get("missing_evidence", [])
    if missing:
        st.markdown("### Missing Evidence")
        bullets(
            f"{prose(_plain_text(item['item']))} _(identified by "
            f"{'AI' if item.get('origin') == 'ai_generated' else 'system'})_"
            for item in missing
        )

    st.markdown("### Investigation Limitations")
    bullets(
        [prose(_plain_text(item)) for item in report.get("limitations", [])]
        + [f"{prose(_plain_text(item))} _(system check)_"
           for item in report.get("system_limitations", [])]
    )

    technical = report.get("technical_classification")
    if technical:
        st.markdown("### Technical Classification")
        render_technical_classification(technical)

    usage = report.get("usage") or {}
    st.caption(
        f"Model: {mono(report.get('model') or 'none')} | "
        f"Tokens used: {usage.get('total_tokens', 'n/a')} | "
        f"LLM status: {llm.get('status', 'unknown')}"
        + (f" | attempts: {llm['attempts']}" if llm.get("attempts") else "")
    )
