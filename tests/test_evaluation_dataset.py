import copy
import json

import pytest

from incident_copilot import evaluation_dataset as ds
from incident_copilot.log_events import parse_log_line
from incident_copilot.technical_classifier import TechnicalCategory


@pytest.fixture(scope="module")
def dataset():
    return ds.load_dataset()


def test_shipped_dataset_covers_every_category_unknown_and_ambiguity(dataset):
    cov = ds.coverage(dataset)

    assert set(cov["per_category"]) == {c.value for c in TechnicalCategory}
    assert all(count >= 1 for count in cov["per_category"].values())
    assert cov["per_category"]["unknown"] >= 2
    assert cov["ambiguous_scenarios"] >= 3
    assert cov["no_incident_scenarios"] >= 3
    assert cov["scenarios"] == cov["incident_scenarios"] + cov["no_incident_scenarios"]


def test_expanded_lines_match_payment_api_format(dataset):
    scenario = dataset["scenarios"][0]
    lines = ds.scenario_log_lines(scenario, dataset)

    assert len(lines) == len(scenario["events"])
    events = [parse_log_line(line) for line in lines]
    assert all(event is not None for event in events)
    assert {event.service for event in events} == {"payment-api"}
    assert lines[0].startswith("2026-11-02T09:00:00Z ")


def test_dataset_hash_is_recorded(dataset):
    assert len(dataset["sha256"]) == 64
    assert dataset["sha256"] == ds.file_sha256(ds.DATASET_PATH)


def _write(tmp_path, data):
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


GOOD = {
    "base_time": "2026-11-02T09:00:00Z",
    "scenarios": [{
        "id": "x", "events": [[0, "ERROR", "boom"]],
        "expected": {"incident": True, "category": "unknown", "root_cause": None},
    }],
}


@pytest.mark.parametrize(
    "mutate,message",
    [
        (lambda d: d["scenarios"].append(copy.deepcopy(d["scenarios"][0])), "unique"),
        (lambda d: d["scenarios"][0]["expected"].update(category="cpu_fire"), "unknown category"),
        (lambda d: d["scenarios"][0].update(events=[[0, "LOUD", "x"]]), "invalid event"),
        (lambda d: d["scenarios"][0]["expected"].update(ambiguous=True), "ambiguous"),
        (lambda d: d["scenarios"][0]["expected"].update(
            root_cause={"keywords": "pool"}), "keywords"),
        (lambda d: d.update(base_time="yesterday"), "base_time"),
    ],
)
def test_invalid_datasets_are_rejected(tmp_path, mutate, message):
    data = copy.deepcopy(GOOD)
    mutate(data)

    with pytest.raises(ds.DatasetError, match=message):
        ds.load_dataset(_write(tmp_path, data))


def test_minimal_dataset_loads(tmp_path):
    assert ds.load_dataset(_write(tmp_path, GOOD))["scenarios"][0]["id"] == "x"


def test_mock_responses_reference_existing_scenarios(dataset):
    mocks = ds.load_mock_responses()
    incident_ids = {s["id"] for s in dataset["scenarios"] if s["expected"]["incident"]}

    assert set(mocks["responses"]) <= incident_ids
    assert any("raw_response" in m for m in mocks["responses"].values())
