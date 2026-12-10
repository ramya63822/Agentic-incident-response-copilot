import pytest

from traffic_simulator import build_payload


def test_default_pattern_is_unchanged():
    payloads = [build_payload(n) for n in range(1, 9)]

    assert [p["simulate_failure"] for p in payloads] == (
        [False] * 5 + [True] * 3
    )
    assert all("scenario" not in p for p in payloads)


def test_named_scenario_applies_to_failure_slots():
    assert "scenario" not in build_payload(1, "db_timeout")
    assert build_payload(6, "db_timeout")["scenario"] == "db_timeout"


def test_mixed_rotates_scenarios_per_cycle():
    assert build_payload(6, "mixed")["scenario"] == "db_timeout"
    assert build_payload(14, "mixed")["scenario"] == "latency_spike"
    assert build_payload(22, "mixed")["scenario"] == "dependency_failure"


def test_unknown_scenario_rejected():
    with pytest.raises(ValueError):
        build_payload(1, "nope")
