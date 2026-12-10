import pytest

from incident_copilot.incident_classifier import classify_incident
from incident_copilot.technical_classifier import (
    TechnicalCategory,
    classify_technical,
)

T = "2026-10-27T10:00:01Z"


def log(level: str, message: str, service: str = "payment-api") -> str:
    return f"{T} {level} {service} {message}"


# One representative evidence set per category.
CATEGORY_CASES = {
    "payment_failure": [
        log("ERROR", "payment declined by processor route=/payments status=402"),
        log("ERROR", "charge failed transaction failed route=/charge"),
    ],
    "database_failure": [
        log("ERROR", "database connection timeout status=500"),
        log("ERROR", "deadlock detected while updating ledger"),
    ],
    "dependency_timeout": [
        log("ERROR", "upstream fraud-check dependency timed out status=504"),
        log("ERROR", "gateway timeout calling dependency=ledger-service"),
    ],
    "authentication_failure": [
        log("ERROR", "authentication failed invalid token status=401"),
        log("WARNING", "unauthorized request rejected status=401"),
    ],
    "rate_limiting": [
        log("WARNING", "rate limit exceeded for merchant status=429"),
        log("WARNING", "too many requests throttled status=429"),
    ],
    "application_server_failure": [
        log("ERROR", "unhandled exception in request handler status=500"),
        log("ERROR", "Traceback (most recent call last): KeyError"),
    ],
    "network_failure": [
        log("ERROR", "connection reset by peer while sending response"),
        log("ERROR", "dns resolution failed for card-network host"),
    ],
    "resource_exhaustion": [
        log("CRITICAL", "database connection pool exhausted"),
        log("ERROR", "worker out of memory"),
    ],
}


def test_every_category_has_a_case():
    expected = {c.value for c in TechnicalCategory} - {"unknown"}
    assert set(CATEGORY_CASES) == expected


@pytest.mark.parametrize("expected,logs", list(CATEGORY_CASES.items()))
def test_each_category_is_detected(expected, logs):
    result = classify_technical(logs)

    assert result["category"] == expected
    assert result["primary_category"] == expected
    assert result["affected_service"] == "payment-api"
    assert result["confidence"] in {"high", "medium"}
    assert result["supporting_evidence"]
    assert all(line in logs for line in result["supporting_evidence"])
    assert result["method"] == "rule_based"
    assert not result["ambiguous"]


@pytest.mark.parametrize(
    "category,severity",
    [
        ("resource_exhaustion", "Critical"),
        ("database_failure", "High"),
        ("dependency_timeout", "High"),
        ("network_failure", "High"),
        ("payment_failure", "High"),
        ("application_server_failure", "High"),
        ("authentication_failure", "Medium"),
        ("rate_limiting", "Medium"),
    ],
)
def test_category_severity(category, severity):
    assert classify_technical(CATEGORY_CASES[category])["severity"] == severity


def test_critical_log_level_escalates_severity():
    result = classify_technical([log("CRITICAL", "rate limit exceeded status=429")])

    assert result["category"] == "rate_limiting"
    assert result["severity"] == "Critical"


def test_specific_cause_outranks_generic_symptom():
    # Database timeout on the payments route: cause beats symptom.
    result = classify_technical([
        log("ERROR", "database connection timeout status=500 route=/payments"),
    ])

    assert result["category"] == "database_failure"
    runner_ups = [item["category"] for item in result["categories"][1:]]
    assert "payment_failure" in runner_ups
    assert "application_server_failure" in runner_ups


def test_pool_exhaustion_outranks_database():
    result = classify_technical([log("ERROR", "database connection pool exhausted")])

    assert result["category"] == "resource_exhaustion"


def test_dependency_names_are_extracted():
    result = classify_technical(CATEGORY_CASES["dependency_timeout"])

    assert result["affected_dependencies"] == ["fraud-check", "ledger-service"]


def test_simulated_payment_route_failure_is_payment_failure():
    simulated = log(
        "ERROR",
        "request failed status=500 route=/payments reason=simulated_failure",
    )

    result = classify_technical([simulated] * 3)

    assert result["category"] == "payment_failure"
    # A 5xx on the payments route is a generic symptom that application
    # server failures share, so it is reported as ambiguous and low confidence
    # (it was "medium" before the evaluation-driven reliability fixes).
    assert result["confidence"] == "low"
    assert result["ambiguous"] is True
    assert "application_server_failure" in result["ambiguous_with"]


def test_generic_server_error_has_low_confidence():
    result = classify_technical(["ERROR request failed status=500"])

    assert result["category"] == "application_server_failure"
    assert result["confidence"] == "low"
    assert result["affected_service"] == "unknown"


def test_ambiguous_evidence_is_flagged_and_capped():
    result = classify_technical([
        log("ERROR", "rate limit exceeded status=429"),
        log("ERROR", "invalid token rejected status=401"),
    ])

    assert result["ambiguous"] is True
    assert result["confidence"] == "low"
    assert {item["category"] for item in result["categories"][:2]} == {
        "rate_limiting", "authentication_failure",
    }
    assert "ambiguous" in result["explanation"]


def test_mixed_evidence_with_clear_majority_is_not_ambiguous():
    result = classify_technical(
        CATEGORY_CASES["database_failure"] * 3
        + [log("WARNING", "rate limit exceeded status=429")]
    )

    assert result["category"] == "database_failure"
    assert result["ambiguous"] is False


def test_multiple_services_reported():
    result = classify_technical([
        log("ERROR", "database unavailable", service="payment-api"),
        log("ERROR", "database unavailable", service="ledger-api"),
    ])

    assert result["affected_service"] == "multiple services"


def test_unknown_when_no_rule_matches():
    result = classify_technical([log("ERROR", "something odd happened")])

    assert result["category"] == "unknown"
    assert result["confidence"] == "none"
    assert result["confidence_score"] == 0.0
    assert result["supporting_evidence"] == []
    assert result["severity"] == "Low"
    assert "manual triage" in result["explanation"]


def test_unknown_with_no_evidence():
    result = classify_technical([])

    assert result["category"] == "unknown"
    assert result["severity"] == "Unknown"
    assert result["explanation"] == "No log evidence available."


def test_latency_is_a_symptom_not_a_category():
    logs = [log("WARNING", "request completed slowly status=200 latency_ms=1600")]

    result = classify_technical(logs)

    assert result["category"] == "unknown"
    assert result["symptoms"][0]["symptom"] == "high_latency"
    assert classify_technical(logs, latency_threshold_ms=2000)["symptoms"] == []


def test_http_5xx_symptom_reported():
    result = classify_technical(CATEGORY_CASES["database_failure"])

    assert {"symptom": "http_5xx", "count": 1,
            "evidence": [CATEGORY_CASES["database_failure"][0]]} in result["symptoms"]


def test_untimestamped_evidence_is_supported():
    result = classify_technical(["ERROR database connection timeout"])

    assert result["category"] == "database_failure"
    assert result["affected_service"] == "unknown"  # "database" is not a service


def test_technical_category_is_independent_of_provenance():
    simulated = [log("ERROR", "database connection timeout reason=simulated_failure")]
    real = [log("ERROR", "database connection timeout")]

    assert classify_technical(simulated)["category"] == "database_failure"
    assert classify_technical(real)["category"] == "database_failure"
    assert classify_incident(simulated)["classification"] == "simulated"
    assert classify_incident(real)["classification"] == "operational_candidate"
    assert "classification" not in classify_technical(simulated)


def test_evidence_is_capped():
    logs = [log("ERROR", f"deadlock detected {i}") for i in range(10)]

    result = classify_technical(logs, max_evidence_per_category=3)

    assert result["categories"][0]["match_count"] == 10
    assert result["supporting_evidence"] == logs[:3]


def test_rejects_invalid_arguments():
    with pytest.raises(ValueError):
        classify_technical(["x"], latency_threshold_ms=0)
    with pytest.raises(ValueError):
        classify_technical(["x"], max_evidence_per_category=0)
