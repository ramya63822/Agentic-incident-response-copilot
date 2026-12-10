"""Deterministic technical classification of incident evidence.

This complements :mod:`incident_copilot.incident_classifier`, which labels
evidence *provenance* (``simulated`` / ``operational_candidate`` / ``mixed``).
This module labels the *technical failure category* and never looks at the
``reason=simulated_failure`` marker, so the two dimensions stay independent.

How it works
------------
Each category has weighted regular-expression rules:

* weight 3 - specific evidence (e.g. ``connection pool exhausted``)
* weight 2 - characteristic evidence (e.g. ``status=429``)
* weight 1 - generic symptom (e.g. a bare ``status=500``)

For every log line, a category scores the highest weight among its matching
rules; a category's score is the sum over lines. The highest score wins;
ties go to the more specific category (lower ``priority``).

``confidence_score`` is a transparent heuristic in [0, 1]:
``0.3 * coverage + 0.3 * margin_over_runner_up + 0.4 * rule_strength``.
The label is capped by evidence quality: ambiguous or generic-only (weight 1)
evidence is at most ``low``; only weight-3 evidence can be ``high``. It is **not** a
calibrated probability and has not been validated against labelled
production incidents. Rule matches are signals, not a diagnosis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from incident_copilot.log_events import FIELD_PATTERN, LOG_LINE_PATTERN


class TechnicalCategory(str, Enum):
    PAYMENT_FAILURE = "payment_failure"
    DATABASE_FAILURE = "database_failure"
    DEPENDENCY_TIMEOUT = "dependency_timeout"
    AUTHENTICATION_FAILURE = "authentication_failure"
    RATE_LIMITING = "rate_limiting"
    APPLICATION_SERVER_FAILURE = "application_server_failure"
    NETWORK_FAILURE = "network_failure"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    UNKNOWN = "unknown"


STRONG, MEDIUM, WEAK = 3, 2, 1

SEVERITY_ORDER = ("Low", "Medium", "High", "Critical")


@dataclass(frozen=True)
class CategoryProfile:
    category: TechnicalCategory
    description: str
    rules: tuple[tuple[re.Pattern[str], int], ...]
    # Lower wins ties: specific causes outrank generic symptoms.
    priority: int
    base_severity: str


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


PROFILES: tuple[CategoryProfile, ...] = (
    CategoryProfile(
        TechnicalCategory.RESOURCE_EXHAUSTION,
        "Exhausted pools, memory, disk, threads or file handles",
        (
            (_rx(r"pool (is )?exhausted|exhausted (connection )?pool"
                 r"|out of memory|outofmemory|\boom(killed)?\b"
                 r"|no space left|disk (is )?full|too many open files"
                 r"|thread pool (is )?(full|saturated)"), STRONG),
            (_rx(r"too many connections|memory limit|cpu throttl"
                 r"|\bexhaust(ed|ion)\b|queue (is )?full"), MEDIUM),
        ),
        priority=1,
        base_severity="Critical",
    ),
    CategoryProfile(
        TechnicalCategory.DATABASE_FAILURE,
        "Database connectivity, query, lock or replication failures",
        (
            (_rx(r"database (connection )?(timeout|unavailable|error|down)"
                 r"|\bdb (connection )?(timeout|unavailable|error)"
                 r"|deadlock|sqlstate|replication lag|scenario=db_"
                 r"|could not connect to (the )?(database|postgres|mysql)"), STRONG),
            (_rx(r"\bdatabase\b|\bsql\b|\bquery (failed|timeout)"
                 r"|postgres|mysql|sqlite"), MEDIUM),
        ),
        priority=2,
        base_severity="High",
    ),
    CategoryProfile(
        TechnicalCategory.DEPENDENCY_TIMEOUT,
        "Upstream or downstream dependencies timing out or unavailable",
        (
            (_rx(r"(upstream|downstream|dependency|third[- ]party)\b[^\n]*"
                 r"(timed out|timeout|unavailable|not responding)"
                 r"|gateway timeout|status=504\b|deadline exceeded"
                 r"|scenario=dependency_"), STRONG),
            (_rx(r"\bupstream\b|\bdependency\b|bad gateway|status=50[23]\b"
                 r"|circuit (breaker )?open"), MEDIUM),
            (_rx(r"timed out|\btimeout\b"), WEAK),
        ),
        priority=3,
        base_severity="High",
    ),
    CategoryProfile(
        TechnicalCategory.NETWORK_FAILURE,
        "Connection resets, refused connections, DNS or TLS problems",
        (
            (_rx(r"connection reset|econnreset|econnrefused|connection refused"
                 r"|network (is )?unreachable|host unreachable|no route to host"
                 r"|dns (lookup|resolution) failed|name resolution"
                 r"|tls handshake|ssl handshake|broken pipe"), STRONG),
            (_rx(r"\bsocket\b|packet loss|\bnetwork\b"), MEDIUM),
        ),
        priority=4,
        base_severity="High",
    ),
    CategoryProfile(
        TechnicalCategory.AUTHENTICATION_FAILURE,
        "Authentication or authorization failures",
        (
            (_rx(r"unauthori[sz]ed|authentication failed|auth(entication)? error"
                 r"|invalid (api )?(token|credentials|signature|api key)"
                 r"|token expired|expired token|access denied"), STRONG),
            (_rx(r"status=40[13]\b|forbidden"), MEDIUM),
        ),
        priority=5,
        base_severity="Medium",
    ),
    CategoryProfile(
        TechnicalCategory.RATE_LIMITING,
        "Requests rejected by rate limits, throttling or quotas",
        (
            (_rx(r"rate limit(ed| exceeded)?|too many requests|quota exceeded"
                 r"|throttl(ed|ing)"), STRONG),
            (_rx(r"status=429\b|retry-after"), MEDIUM),
        ),
        priority=6,
        base_severity="Medium",
    ),
    CategoryProfile(
        TechnicalCategory.PAYMENT_FAILURE,
        "Payment-processing failures (declines, charge or transaction errors)",
        (
            (_rx(r"payment (declined|failed|rejected|error)|card declined"
                 r"|charge failed|transaction failed|insufficient funds"
                 r"|payment processor"), STRONG),
            (_rx(r"route=/(payments|charge)\S*[^\n]*status=5\d\d"
                 r"|status=5\d\d[^\n]*route=/(payments|charge)"), MEDIUM),
        ),
        priority=7,
        base_severity="High",
    ),
    CategoryProfile(
        TechnicalCategory.APPLICATION_SERVER_FAILURE,
        "Unhandled exceptions, crashes and generic server errors",
        (
            (_rx(r"traceback|unhandled exception|stack trace|segmentation fault"
                 r"|worker (crashed|died|exited)|nullpointer|panic:"
                 r"|internal server error"), STRONG),
            (_rx(r"\bexception\b|\bcrash(ed)?\b"), MEDIUM),
            (_rx(r"status=5\d\d\b|\bhttp 5\d\d\b"), WEAK),
        ),
        priority=8,
        base_severity="High",
    ),
)

PROFILE_BY_CATEGORY = {profile.category: profile for profile in PROFILES}

AMBIGUITY_RATIO = 0.75
DEFAULT_LATENCY_THRESHOLD_MS = 1000.0
DEPENDENCY_NAME_PATTERN = _rx(
    r"(?:upstream|downstream)\s+(?!(?:dependency|service|request)\b)([a-z][\w.-]*)"
    r"|dependency=([\w.-]+)"
)


def _field(line: str, key: str) -> str | None:
    for match in FIELD_PATTERN.finditer(line):
        if match.group("key") == key:
            return match.group("value")
    return None


def _latency_ms(line: str) -> float | None:
    value = _field(line, "latency_ms")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _level_and_service(line: str) -> tuple[str | None, str | None]:
    match = LOG_LINE_PATTERN.match(line.strip())
    if match:
        return match.group("level"), match.group("service")
    # Tolerate un-timestamped evidence such as "ERROR payment-api ...".
    # Only hyphenated tokens (e.g. "payment-api") are treated as services.
    parts = line.split()
    if parts and parts[0].isupper() and parts[0].isalpha():
        service = (
            parts[1]
            if len(parts) > 1 and "-" in parts[1] and "=" not in parts[1]
            else None
        )
        return parts[0], service
    return None, None


def _line_score(profile: CategoryProfile, line: str) -> int:
    return max(
        (weight for pattern, weight in profile.rules if pattern.search(line)),
        default=0,
    )


def _symptoms(lines: list[str], latency_threshold_ms: float) -> list[dict]:
    """Cross-cutting observations that are not categories by themselves."""
    symptoms = []
    server_errors = [
        line for line in lines
        if (status := _field(line, "status")) and status.startswith("5")
    ]
    if server_errors:
        symptoms.append({
            "symptom": "http_5xx",
            "count": len(server_errors),
            "evidence": server_errors[:3],
        })
    slow = [
        line for line in lines
        if (latency := _latency_ms(line)) is not None
        and latency >= latency_threshold_ms
    ]
    if slow:
        symptoms.append({
            "symptom": "high_latency",
            "count": len(slow),
            "threshold_ms": latency_threshold_ms,
            "evidence": slow[:3],
        })
    return symptoms


def _confidence(
    top_score: int,
    runner_up_score: int,
    matched_lines: int,
    total_lines: int,
    strongest_rule: int,
    ambiguous: bool,
) -> tuple[float, str]:
    coverage = matched_lines / total_lines if total_lines else 0.0
    margin = (top_score - runner_up_score) / top_score if top_score else 0.0
    strength = strongest_rule / STRONG
    score = round(0.3 * coverage + 0.3 * margin + 0.4 * strength, 2)
    if ambiguous or strongest_rule <= WEAK:
        # Ambiguous or generic-only evidence never yields more than "low".
        return score, "low"
    if score >= 0.75 and strongest_rule >= STRONG:
        return score, "high"
    if score >= 0.45:
        return score, "medium"
    return score, "low"


def _severity(base: str, levels: list[str]) -> str:
    if any(level in {"CRITICAL", "FATAL"} for level in levels):
        return "Critical"
    return base


def _unknown(lines: list[str], symptoms: list[dict], services: list[str]) -> dict:
    return {
        "category": TechnicalCategory.UNKNOWN.value,
        "primary_category": TechnicalCategory.UNKNOWN.value,
        "affected_service": services[0] if len(services) == 1 else (
            "multiple services" if services else "unknown"
        ),
        "affected_dependencies": [],
        "severity": "Low" if lines else "Unknown",
        "confidence": "none",
        "confidence_score": 0.0,
        "ambiguous": False,
        "supporting_evidence": [],
        "categories": [],
        "symptoms": symptoms,
        "method": "rule_based",
        "explanation": (
            "No technical classification rule matched the evidence; "
            "manual triage is required."
            if lines
            else "No log evidence available."
        ),
    }


def classify_technical(
    logs: list[str],
    latency_threshold_ms: float = DEFAULT_LATENCY_THRESHOLD_MS,
    max_evidence_per_category: int = 5,
) -> dict:
    """Classify the technical failure category of incident evidence.

    Returns a dict with ``category`` (also exposed as ``primary_category``),
    ``affected_service``, ``affected_dependencies``, ``severity``,
    ``confidence`` (``high``/``medium``/``low``/``none``),
    ``confidence_score``, ``ambiguous``, ``supporting_evidence``, a ranked
    ``categories`` list, ``symptoms`` and an ``explanation``.
    """
    if latency_threshold_ms <= 0:
        raise ValueError("latency_threshold_ms must be positive")
    if max_evidence_per_category < 1:
        raise ValueError("max_evidence_per_category must be at least 1")

    lines = [str(line).strip() for line in logs if str(line).strip()]
    symptoms = _symptoms(lines, latency_threshold_ms)
    parsed = [_level_and_service(line) for line in lines]
    all_services = sorted({service for _, service in parsed if service})

    scores: dict[TechnicalCategory, int] = {}
    matched: dict[TechnicalCategory, list[int]] = {}
    strongest: dict[TechnicalCategory, int] = {}

    for index, line in enumerate(lines):
        for profile in PROFILES:
            weight = _line_score(profile, line)
            if weight:
                scores[profile.category] = scores.get(profile.category, 0) + weight
                matched.setdefault(profile.category, []).append(index)
                strongest[profile.category] = max(
                    strongest.get(profile.category, 0), weight
                )

    if not scores:
        return _unknown(lines, symptoms, all_services)

    ranked = sorted(
        scores,
        key=lambda category: (
            -scores[category], PROFILE_BY_CATEGORY[category].priority
        ),
    )
    top = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    runner_up_score = scores[runner_up] if runner_up else 0
    ambiguous = runner_up_score >= AMBIGUITY_RATIO * scores[top]

    score, label = _confidence(
        scores[top],
        runner_up_score,
        len(matched[top]),
        len(lines),
        strongest[top],
        ambiguous,
    )

    top_indexes = matched[top]
    supporting = [lines[i] for i in top_indexes][:max_evidence_per_category]
    services = sorted({parsed[i][1] for i in top_indexes if parsed[i][1]})
    affected_service = (
        services[0] if len(services) == 1
        else "multiple services" if services else "unknown"
    )
    dependencies = sorted({
        (match.group(1) or match.group(2)).lower()
        for i in top_indexes
        for match in DEPENDENCY_NAME_PATTERN.finditer(lines[i])
    }) if top is TechnicalCategory.DEPENDENCY_TIMEOUT else []

    severity = _severity(
        PROFILE_BY_CATEGORY[top].base_severity,
        [parsed[i][0] for i in top_indexes if parsed[i][0]],
    )

    categories = [
        {
            "category": category.value,
            "score": scores[category],
            "match_count": len(matched[category]),
            "description": PROFILE_BY_CATEGORY[category].description,
            "evidence": [lines[i] for i in matched[category]][
                :max_evidence_per_category
            ],
        }
        for category in ranked
    ]

    explanation = (
        f"Category '{top.value}' scored {scores[top]} across "
        f"{len(top_indexes)} of {len(lines)} evidence line(s)"
    )
    if runner_up:
        explanation += (
            f"; runner-up '{runner_up.value}' scored {runner_up_score}"
        )
    explanation += "."
    if ambiguous:
        explanation += (
            " Evidence is ambiguous between these categories; "
            "confidence is capped at low."
        )
    explanation += (
        " Rule matches indicate likely failure modes, not a confirmed root cause."
    )

    return {
        "category": top.value,
        "primary_category": top.value,
        "affected_service": affected_service,
        "affected_dependencies": dependencies,
        "severity": severity,
        "confidence": label,
        "confidence_score": score,
        "ambiguous": ambiguous,
        "supporting_evidence": supporting,
        "categories": categories,
        "symptoms": symptoms,
        "method": "rule_based",
        "explanation": explanation,
    }
