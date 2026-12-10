"""Retrieve operational knowledge using ChromaDB semantic search.

Retrieval is metadata-aware:

* runbooks and historical incidents are searched separately (ChromaDB
  ``where`` filter on ``type``) so both source types are considered;
* chunks tagged with categories/services that do not match the incident are
  filtered out; untagged chunks are treated as general guidance and kept;
* matching category/service tags add a small, documented relevance boost;
* if filtering would remove every runbook, the unfiltered runbooks are kept
  (general guidance is better than none) and ``filters_relaxed`` records
  this. Historical incidents are never relaxed: unrelated history is noise
  and would only bias the investigation.
* when the classifier reports the category as ``unknown``, historical
  incidents are not retrieved at all and runbooks are marked
  ``general_guidance``. Embedding similarity alone does not separate
  relevant from irrelevant documents well enough to justify presenting
  past incidents as related (the evaluation found the distance ranges of
  relevant and irrelevant documents overlap heavily).

Every returned item carries a citation id (``RB-n`` / ``HI-n``) and source
attribution (file, section or incident id, chunk index, relevance).
"""

from __future__ import annotations

import re

from incident_copilot.document_processor import split_tags
from incident_copilot.vector_store import search_knowledge

SOURCE_RUNBOOK = "runbook"
SOURCE_HISTORICAL = "historical_incident"
SOURCE_TYPES = (SOURCE_RUNBOOK, SOURCE_HISTORICAL)
RESULT_KEYS = {SOURCE_RUNBOOK: "runbooks", SOURCE_HISTORICAL: "historical_incidents"}
CITATION_PREFIX = {SOURCE_RUNBOOK: "RB", SOURCE_HISTORICAL: "HI"}

RELAXABLE_SOURCE_TYPES = (SOURCE_RUNBOOK,)
UNKNOWN_CATEGORY = "unknown"

CATEGORY_BOOST = 0.10
SERVICE_BOOST = 0.05
CANDIDATE_MULTIPLIER = 3
DEFAULT_MAX_DISTANCE = 0.75
GENERIC_SERVICES = {"", "unknown", "multiple services"}
MAX_QUERY_MESSAGES = 5

# Log noise that hurts semantic search: timestamps, ids and numeric values.
TIMESTAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\S+\s+")
LEVEL_PATTERN = re.compile(r"^(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\s+")
NOISY_FIELD_PATTERN = re.compile(
    r"\b(request_id|trace_id|span_id|amount|latency_ms|reason|scenario)=\S+"
)
UUID_PATTERN = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
STATUS_PATTERN = re.compile(r"\bstatus=(\d{3})\b")
ROUTE_PATTERN = re.compile(r"\broute=(\S+)")
WHITESPACE = re.compile(r"\s+")


def normalize_log_message(line: str) -> str:
    """Reduce a log line to its searchable message."""
    text = TIMESTAMP_PATTERN.sub("", str(line).strip())
    text = LEVEL_PATTERN.sub("", text)
    text = NOISY_FIELD_PATTERN.sub("", text)
    text = UUID_PATTERN.sub("", text)
    text = STATUS_PATTERN.sub(r"HTTP \1", text)
    text = ROUTE_PATTERN.sub(r"route \1", text)
    return WHITESPACE.sub(" ", text).strip()


def build_retrieval_query(
    incident: dict,
    current_logs: list[str],
    technical_classification: dict | None = None,
    max_messages: int = MAX_QUERY_MESSAGES,
) -> str:
    """Build a focused semantic-search query for an incident.

    Combines the title, service, technical category (with its description
    and symptoms) and up to ``max_messages`` distinct normalised log
    messages. Request ids, UUIDs, amounts and timestamps are removed.
    """
    parts: list[str] = [
        str(incident.get("title", "")),
        str(incident.get("service", "")),
    ]

    technical = technical_classification or {}
    category = technical.get("category") or technical.get("primary_category")
    if category and category != "unknown":
        parts.append(category.replace("_", " "))
        descriptions = [
            item.get("description", "")
            for item in technical.get("categories", [])
            if item.get("category") == category
        ]
        parts.extend(descriptions[:1])
    for symptom in technical.get("symptoms", []):
        parts.append(
            {"http_5xx": "HTTP 5xx errors", "high_latency": "high latency slow requests"}
            .get(symptom.get("symptom"), "")
        )

    description = str(incident.get("description", ""))
    if description and not description.startswith("Detected "):
        parts.append(description)

    messages: list[str] = []
    for line in current_logs:
        message = normalize_log_message(line)
        if message and message not in messages:
            messages.append(message)
        if len(messages) >= max_messages:
            break
    parts.extend(messages)

    return WHITESPACE.sub(" ", " ".join(part for part in parts if part)).strip()


def _matches(tags: list[str], value: str | None) -> bool | None:
    """True/False when both sides are known, None when not applicable."""
    if not tags or not value:
        return None
    return value in tags


def _to_evidence(result: dict, category: str | None, service: str | None) -> dict:
    metadata = result.get("metadata") or {}
    categories = split_tags(metadata.get("categories"))
    services = split_tags(metadata.get("services"))
    similarity = round(1 - result["distance"], 4)
    category_match = _matches(categories, category)
    service_match = _matches(services, service)
    boost = (CATEGORY_BOOST if category_match else 0.0) + (
        SERVICE_BOOST if service_match else 0.0
    )
    return {
        "source": result["source"],
        "content": result["content"],
        "relevance_score": round(similarity + boost, 4),
        "similarity": similarity,
        "distance": result["distance"],
        "type": result["type"],
        "metadata": metadata,
        "title": metadata.get("title"),
        "section": metadata.get("section"),
        "chunk_index": metadata.get("chunk_index"),
        "incident_id": metadata.get("incident_id"),
        "categories": categories,
        "services": services,
        "category_match": category_match,
        "service_match": service_match,
    }


def retrieve_evidence(
    query: str,
    top_k: int = 3,
    category: str | None = None,
    service: str | None = None,
    max_distance: float = DEFAULT_MAX_DISTANCE,
) -> dict:
    """Retrieve relevant runbooks and historical incidents.

    ``top_k`` applies per source type. ``category`` and ``service`` enable
    metadata filtering and boosting; ``"unknown"`` and generic service
    labels disable the corresponding filter.
    """

    if not query.strip():
        raise ValueError("Query cannot be empty")

    if top_k < 1:
        raise ValueError("top_k must be at least 1")

    # An explicitly *unknown* category means the classifier found no failure
    # mode. Similarity alone cannot tell which past incident matches, so
    # historical incidents are excluded and runbooks are marked as general
    # guidance. ``None`` (no classification supplied) keeps plain search.
    category_unknown = category == UNKNOWN_CATEGORY
    category = None if category in (None, UNKNOWN_CATEGORY) else category
    service = None if (service or "").strip() in GENERIC_SERVICES else service

    output: dict = {
        "query": query,
        "runbooks": [],
        "historical_incidents": [],
        "filters": {"category": category, "service": service},
        "filters_relaxed": [],
        "filtered_out": 0,
        "category_unknown": category_unknown,
        "excluded_source_types": [SOURCE_HISTORICAL] if category_unknown else [],
    }

    for source_type in SOURCE_TYPES:
        if source_type in output["excluded_source_types"]:
            continue
        candidates = [
            _to_evidence(result, category, service)
            for result in search_knowledge(
                query,
                top_k=top_k * CANDIDATE_MULTIPLIER,
                max_distance=max_distance,
                source_type=source_type,
            )
        ]

        kept = [
            item for item in candidates
            if item["category_match"] is not False
            and item["service_match"] is not False
        ]
        output["filtered_out"] += len(candidates) - len(kept)

        if candidates and not kept and source_type in RELAXABLE_SOURCE_TYPES:
            kept = candidates
            output["filters_relaxed"].append(source_type)

        kept.sort(key=lambda item: item["relevance_score"], reverse=True)

        selected = kept[:top_k]
        for rank, item in enumerate(selected, start=1):
            item["citation_id"] = f"{CITATION_PREFIX[source_type]}-{rank}"
            item["general_guidance"] = category_unknown
        output[RESULT_KEYS[source_type]] = selected

    return output
