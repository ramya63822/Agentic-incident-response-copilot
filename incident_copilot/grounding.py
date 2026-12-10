"""Deterministic evidence grounding for AI investigation reports.

Every piece of evidence the model may see gets a citation id:

* ``LOG-n`` - a line of the current incident's log evidence (primary evidence)
* ``RB-n``  - a retrieved runbook chunk (guidance, not proof)
* ``HI-n``  - a retrieved historical-incident chunk (context, not proof)

The functions here check the model's output against that catalog:

* observed facts must cite valid evidence; facts with no valid citation are
  matched lexically against current log lines as a transparent fallback,
  otherwise they are moved to ``unsupported_claims``;
* AI hypotheses are labelled ``log_supported`` / ``context_only`` /
  ``unsupported`` and their confidence is capped accordingly;
* a root cause can only be confirmed by a high-confidence hypothesis
  supported by current-log evidence, and never while historical incidents
  were retrieved;
* missing evidence and investigation limitations are listed explicitly.

None of this proves a diagnosis is correct; it only ensures claims are tied
to evidence that actually exists.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

KIND_LOG = "log"
KIND_RUNBOOK = "runbook"
KIND_HISTORICAL = "historical_incident"

ID_PREFIX = {KIND_LOG: "LOG", KIND_RUNBOOK: "RB", KIND_HISTORICAL: "HI"}
CITATION_PATTERN = re.compile(r"\b(?:LOG|RB|HI)-\d+\b")

GROUNDING_LOG = "log_supported"
GROUNDING_CONTEXT = "context_only"
GROUNDING_NONE = "unsupported"

CONFIDENCE_LEVELS = ("Low", "Medium", "High")
NOT_ASSESSED = "Not assessed"

# Lexical fallback: a claim matches a log line when it shares at least
# MIN_SHARED_TOKENS informative tokens covering MIN_TOKEN_COVERAGE of the
# claim's informative tokens.
MIN_SHARED_TOKENS = 2
MIN_TOKEN_COVERAGE = 0.5

STOPWORDS = frozenset(
    "the and for with was were are this that from into has have had been "
    "not but all any can may might could would should its their there "
    "log logs line lines entry entries detected observed shows show showed "
    "current incident request requests".split()
)
TOKEN_PATTERN = re.compile(r"[a-z]+|\d+")

# Evidence a responder would normally want per technical category. This
# prototype only has logs and a small knowledge base, so most of it is
# reported as missing rather than silently assumed.
EXPECTED_EVIDENCE: dict[str, tuple[str, ...]] = {
    "payment_failure": (
        "Payment processor/gateway status and decline reason codes",
        "Transaction success-rate metrics for the affected period",
    ),
    "database_failure": (
        "Database health, connection-pool and query-latency metrics",
        "Database server logs for the incident window",
    ),
    "dependency_timeout": (
        "Health and latency metrics of the named upstream dependency",
        "Distributed traces showing where request time is spent",
    ),
    "authentication_failure": (
        "Identity-provider status and credential/token rotation history",
    ),
    "rate_limiting": (
        "Rate-limit configuration and per-client request volumes",
    ),
    "application_server_failure": (
        "Full stack traces and application error tracking for the window",
        "Recent deployment and configuration-change history",
    ),
    "network_failure": (
        "Network/DNS/TLS health checks between the affected hosts",
    ),
    "resource_exhaustion": (
        "CPU, memory, disk and connection-pool utilisation metrics",
    ),
    "unknown": (
        "A confirmed failure category (no classification rule matched)",
    ),
}
ALWAYS_MISSING = (
    "Production metrics, traces and deployment history "
    "(not integrated in this prototype)",
)


# --------------------------------------------------------------------------
# Evidence catalog
# --------------------------------------------------------------------------


def build_evidence_catalog(
    current_logs: Iterable[str], retrieved: dict | None
) -> list[dict]:
    """Assign stable citation ids to current logs and retrieved context.

    Retrieved items keep a ``citation_id`` already set by the retriever;
    otherwise ids are assigned in order. The result is deterministic for a
    given state, so it can be rebuilt by any graph node.
    """
    catalog: list[dict] = []
    for index, line in enumerate(
        (str(line) for line in current_logs if str(line).strip()), start=1
    ):
        catalog.append({
            "id": f"LOG-{index}",
            "kind": KIND_LOG,
            "text": line,
            "source": "current incident logs",
        })

    retrieved = retrieved or {}
    for key, kind in (("runbooks", KIND_RUNBOOK), ("historical_incidents", KIND_HISTORICAL)):
        for index, item in enumerate(retrieved.get(key) or [], start=1):
            if not isinstance(item, dict):
                continue
            catalog.append({
                "id": item.get("citation_id") or f"{ID_PREFIX[kind]}-{index}",
                "kind": kind,
                "text": str(item.get("content", "")),
                "source": item.get("source")
                or item.get("id")
                or "unknown source",
                "section": item.get("section"),
                "title": item.get("title"),
                "chunk_index": item.get("chunk_index")
                if "chunk_index" in item
                else (item.get("metadata") or {}).get("chunk_index"),
                "incident_id": item.get("incident_id")
                or (item.get("metadata") or {}).get("incident_id"),
                "relevance_score": item.get("relevance_score"),
            })
    return catalog


def catalog_index(catalog: list[dict]) -> dict[str, dict]:
    return {item["id"]: item for item in catalog}


def log_citation_for_line(catalog: list[dict], line: str) -> str | None:
    for item in catalog:
        if item["kind"] == KIND_LOG and item["text"] == line:
            return item["id"]
    return None


# --------------------------------------------------------------------------
# Citation extraction and lexical fallback
# --------------------------------------------------------------------------


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in TOKEN_PATTERN.findall(text.lower())
        if token not in STOPWORDS and (token.isdigit() or len(token) >= 3)
    }


def lexical_log_matches(statement: str, catalog: list[dict]) -> list[str]:
    """Return LOG ids whose text shares enough informative tokens."""
    claim = _tokens(statement)
    if not claim:
        return []
    matches = []
    for item in catalog:
        if item["kind"] != KIND_LOG:
            continue
        shared = claim & _tokens(item["text"])
        if (
            len(shared) >= MIN_SHARED_TOKENS
            and len(shared) / len(claim) >= MIN_TOKEN_COVERAGE
        ):
            matches.append(item["id"])
    return matches


def _collect_ids(*values) -> list[str]:
    """Collect citation ids from id lists and free text, preserving order."""
    found: list[str] = []
    for value in values:
        items = value if isinstance(value, list) else [value]
        for item in items:
            if item is None:
                continue
            for match in CITATION_PATTERN.findall(str(item)):
                if match not in found:
                    found.append(match)
    return found


def _split_valid(ids: list[str], index: dict[str, dict]) -> tuple[list[str], list[str]]:
    valid = [i for i in ids if i in index]
    invalid = [i for i in ids if i not in index]
    return valid, invalid


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


# --------------------------------------------------------------------------
# Observed facts
# --------------------------------------------------------------------------


def ground_observed_facts(
    raw_facts: list, catalog: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Return (grounded_facts, unsupported_claims).

    A fact is grounded when it cites at least one valid evidence id, or when
    the lexical fallback matches it to a current log line.
    """
    index = catalog_index(catalog)
    grounded: list[dict] = []
    unsupported: list[dict] = []

    for raw in raw_facts:
        if isinstance(raw, dict):
            statement = str(raw.get("statement") or raw.get("fact") or "").strip()
            cited = _collect_ids(raw.get("evidence_ids"), raw.get("evidence"), statement)
        else:
            statement = str(raw).strip()
            cited = _collect_ids(statement)

        if not statement:
            continue

        valid, invalid = _split_valid(cited, index)
        method = "citation"
        if not valid:
            valid = lexical_log_matches(statement, catalog)
            method = "lexical_match"

        if not valid:
            unsupported.append({
                "kind": "observed_fact",
                "statement": statement,
                "invalid_evidence_ids": invalid,
                "reason": (
                    "Cited evidence ids do not exist."
                    if invalid
                    else "No evidence id was cited and no current log line matched."
                ),
            })
            continue

        kinds = {index[i]["kind"] for i in valid}
        grounded.append({
            "statement": statement,
            "evidence_ids": valid,
            "invalid_evidence_ids": invalid,
            "grounding": "current_logs" if KIND_LOG in kinds else "retrieved_context",
            "grounding_method": method,
        })

    return grounded, unsupported


# --------------------------------------------------------------------------
# Hypotheses
# --------------------------------------------------------------------------


def normalize_confidence(value) -> str:
    """Map free-form model confidence to High/Medium/Low/Not assessed."""
    if not isinstance(value, str):
        return NOT_ASSESSED
    text = value.strip().lower()
    for level in ("high", "medium", "low"):
        if text.startswith(level):
            return level.capitalize()
    return NOT_ASSESSED


def _cap(confidence: str, ceiling: str) -> str:
    if confidence == NOT_ASSESSED:
        return confidence
    if CONFIDENCE_LEVELS.index(confidence) > CONFIDENCE_LEVELS.index(ceiling):
        return ceiling
    return confidence


def ground_hypotheses(raw_causes: list, catalog: list[dict]) -> list[dict]:
    """Normalise AI hypotheses and attach grounding information.

    Raises ``RuntimeError`` for structurally invalid items, matching the
    original verification contract.
    """
    index = catalog_index(catalog)
    hypotheses: list[dict] = []

    for cause in raw_causes:
        if isinstance(cause, str):
            cause = {
                "hypothesis": cause,
                "confidence": NOT_ASSESSED,
                "supporting_evidence": [],
                "missing_evidence": [],
            }
        elif isinstance(cause, dict):
            cause = dict(cause)
            if not isinstance(cause.get("hypothesis"), str):
                raise RuntimeError(
                    "Each possible cause must have a hypothesis string."
                )
            cause.setdefault("supporting_evidence", [])
            cause.setdefault("missing_evidence", [])
        else:
            raise RuntimeError(
                "Each possible cause must be a string or JSON object."
            )

        for field in ("supporting_evidence", "missing_evidence"):
            value = cause[field]
            if isinstance(value, str):
                cause[field] = [value]
            elif not isinstance(value, list):
                raise RuntimeError(
                    f"Possible cause {field} must be a list or string."
                )

        cited = _collect_ids(
            cause.get("evidence_ids"),
            cause.get("supporting_evidence_ids"),
            cause["supporting_evidence"],
        )
        valid, invalid = _split_valid(cited, index)
        method = "citation"
        if not any(index[i]["kind"] == KIND_LOG for i in valid):
            lexical = []
            for text in cause["supporting_evidence"]:
                lexical += [
                    i for i in lexical_log_matches(str(text), catalog)
                    if i not in lexical
                ]
            if lexical:
                valid = valid + [i for i in lexical if i not in valid]
                method = "lexical_match" if len(lexical) == len(valid) else "mixed"

        kinds = {index[i]["kind"] for i in valid}
        if KIND_LOG in kinds:
            grounding = GROUNDING_LOG
        elif kinds:
            grounding = GROUNDING_CONTEXT
        else:
            grounding = GROUNDING_NONE

        model_confidence = cause.get("confidence")
        confidence = normalize_confidence(model_confidence)
        if grounding != GROUNDING_LOG:
            # Context or nothing cannot support more than a low-confidence lead.
            confidence = _cap(confidence, "Low")

        cause.update({
            "confidence": confidence,
            "model_confidence": model_confidence,
            "evidence_ids": valid,
            "invalid_evidence_ids": invalid,
            "grounding": grounding,
            "grounding_method": method if valid else None,
            "origin": "ai_generated",
        })
        hypotheses.append(cause)

    return hypotheses


# --------------------------------------------------------------------------
# Rule-based causes, root-cause verification, missing evidence
# --------------------------------------------------------------------------


def rule_based_causes(
    technical: dict | None, catalog: list[dict], limit: int = 2
) -> list[dict]:
    """Candidate causes from the deterministic technical classifier."""
    if not technical or technical.get("category") in (None, "unknown"):
        return []
    causes = []
    for rank, item in enumerate(technical.get("categories", [])[:limit]):
        ids = [
            citation
            for line in item.get("evidence", [])
            if (citation := log_citation_for_line(catalog, line))
        ]
        causes.append({
            "category": item["category"],
            "description": item.get("description", ""),
            "rank": rank + 1,
            "match_count": item.get("match_count", 0),
            "confidence": technical.get("confidence") if rank == 0 else "runner-up",
            "evidence_ids": ids,
            "origin": "rule_based",
        })
    return causes


CONFIRMABLE_CLASSIFICATION_CONFIDENCE = ("high", "medium")
_WITHHELD = "Root cause confirmation was withheld because "


def hypothesis_matches_category(text: str, category: str | None) -> bool:
    """True when the hypothesis describes a mechanism of ``category``.

    Uses the classifier's own mechanism ("specific") rules on the
    hypothesis text. This is a coarse, category-level consistency check: it
    cannot tell two mechanisms within one category apart.
    """
    from incident_copilot.technical_classifier import (
        PROFILE_BY_CATEGORY,
        SPECIFIC,
        TechnicalCategory,
    )

    try:
        profile = PROFILE_BY_CATEGORY.get(TechnicalCategory(category))
    except ValueError:
        return False
    if profile is None:
        return False
    return any(
        rule.kind == SPECIFIC and rule.pattern.search(text or "")
        for rule in profile.rules
    )


def _classification_blockers(technical: dict) -> list[str]:
    category = technical.get("category") or technical.get("primary_category")
    confidence = str(technical.get("confidence") or "none")
    blockers = []
    if not category or category == "unknown":
        blockers.append(
            _WITHHELD + "rule-based classification could not identify the "
            "failure category, so the logs do not establish a failure mechanism."
        )
    elif technical.get("ambiguous"):
        blockers.append(
            _WITHHELD + f"rule-based classification is ambiguous between "
            f"'{category}' and {', '.join(technical.get('ambiguous_with') or ['another category'])}."
        )
    elif confidence not in CONFIRMABLE_CLASSIFICATION_CONFIDENCE:
        blockers.append(
            _WITHHELD + f"rule-based classification confidence is '{confidence}'."
        )
    return blockers


def verify_root_cause(
    model_claimed: bool,
    hypotheses: list[dict],
    historical_retrieved: bool,
    technical: dict | None = None,
) -> dict:
    """Decide whether a root cause may be reported as confirmed.

    Requires a High-confidence hypothesis that cites current logs and no
    retrieved historical incidents. When ``technical`` (the rule-based
    classification) is supplied, as it always is in the investigation graph,
    confirmation additionally requires a known, unambiguous category with at
    least medium confidence, and a supporting hypothesis that describes a
    mechanism of that category. Valid citations alone show that lines exist,
    not that they establish the claimed cause. ``technical=None`` keeps the
    original checks for direct callers.
    """
    reasons: list[str] = []
    log_supported_high = [
        h["hypothesis"]
        for h in hypotheses
        if h["grounding"] == GROUNDING_LOG and h["confidence"] == "High"
    ]
    supported = log_supported_high

    confirmed = bool(model_claimed)
    if not model_claimed:
        reasons.append("The model did not claim a confirmed root cause.")
    else:
        if historical_retrieved:
            confirmed = False
            reasons.append(
                "Root cause confirmation was withheld because historical "
                "evidence was retrieved. Verify the cause against direct "
                "evidence from the current incident."
            )
        if not log_supported_high:
            confirmed = False
            reasons.append(
                "Root cause confirmation was withheld because no "
                "high-confidence hypothesis cites current-log evidence."
            )
        if technical is not None:
            blockers = _classification_blockers(technical)
            category = technical.get("category") or technical.get("primary_category")
            if log_supported_high and not blockers:
                supported = [
                    h for h in log_supported_high
                    if hypothesis_matches_category(h, category)
                ]
                if not supported:
                    blockers.append(
                        _WITHHELD + "no log-supported high-confidence hypothesis "
                        f"describes a '{category}' mechanism; the cited lines "
                        "do not establish the claimed cause."
                    )
            if blockers:
                confirmed = False
                reasons.extend(blockers)
        if confirmed:
            reasons.append(
                "Confirmed by a high-confidence hypothesis citing current-log "
                "evidence. An engineer must still verify before acting."
            )

    return {
        "confirmed": confirmed,
        "model_claimed": bool(model_claimed),
        "supported_by": supported if confirmed else [],
        "reasons": reasons,
    }


def detect_missing_evidence(
    technical: dict | None,
    catalog: list[dict],
    hypotheses: list[dict],
) -> list[dict]:
    """List evidence that would be needed but is not available."""
    missing: list[dict] = []

    def add(item: str, origin: str) -> None:
        if all(entry["item"].lower() != item.lower() for entry in missing):
            missing.append({"item": item, "origin": origin})

    kinds = {item["kind"] for item in catalog}
    if KIND_LOG not in kinds:
        add("Current incident log evidence", "rule_based")
    if KIND_RUNBOOK not in kinds:
        add("A runbook relevant to this incident (none retrieved)", "rule_based")

    category = (technical or {}).get("category", "unknown")
    for item in EXPECTED_EVIDENCE.get(category, ()):
        add(item, "rule_based")
    for item in ALWAYS_MISSING:
        add(item, "rule_based")

    for hypothesis in hypotheses:
        for item in hypothesis.get("missing_evidence", []):
            if str(item).strip():
                add(str(item).strip(), "ai_generated")

    return missing
