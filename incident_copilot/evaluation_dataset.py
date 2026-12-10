"""Load and validate the labelled evaluation dataset.

The dataset (``data/evaluation/scenarios.json``) stores each scenario as
compact ``[offset_seconds, level, message]`` events plus hand-assigned
labels. :func:`scenario_log_lines` expands the events into log lines in the
exact format written by ``payment_api.py``, so detectors and classifiers see
realistic input. Mocked LLM responses live in a separate file
(``mock_llm_responses.json``) so labels and model outputs never mix.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

from incident_copilot.log_events import parse_timestamp
from incident_copilot.technical_classifier import TechnicalCategory

BASE_DIR = Path(__file__).resolve().parent.parent
EVALUATION_DIR = BASE_DIR / "data" / "evaluation"
DATASET_PATH = EVALUATION_DIR / "scenarios.json"
MOCK_RESPONSES_PATH = EVALUATION_DIR / "mock_llm_responses.json"

CATEGORIES = tuple(category.value for category in TechnicalCategory)
LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "FATAL"}


class DatasetError(ValueError):
    """Raised when the evaluation dataset is malformed."""


def file_sha256(path: Path) -> str:
    """Hash a file so results can be tied to the exact dataset used."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _validate_scenario(scenario: dict) -> None:
    sid = scenario.get("id")
    if not sid or not isinstance(sid, str):
        raise DatasetError("Every scenario needs a string 'id'.")
    events = scenario.get("events")
    if not isinstance(events, list) or not events:
        raise DatasetError(f"{sid}: 'events' must be a non-empty list.")
    for event in events:
        if (
            not isinstance(event, list) or len(event) != 3
            or not isinstance(event[0], (int, float))
            or event[1] not in LEVELS or not str(event[2]).strip()
        ):
            raise DatasetError(f"{sid}: invalid event {event!r}.")

    expected = scenario.get("expected")
    if not isinstance(expected, dict) or not isinstance(expected.get("incident"), bool):
        raise DatasetError(f"{sid}: 'expected.incident' must be true or false.")
    if not expected["incident"]:
        return

    category = expected.get("category")
    if category not in CATEGORIES:
        raise DatasetError(f"{sid}: unknown category {category!r}.")
    acceptable = expected.get("acceptable_categories") or [category]
    if category not in acceptable or not set(acceptable) <= set(CATEGORIES):
        raise DatasetError(f"{sid}: invalid acceptable_categories {acceptable!r}.")
    if not isinstance(expected.get("ambiguous", False), bool):
        raise DatasetError(f"{sid}: 'ambiguous' must be a boolean.")
    if expected.get("ambiguous") and len(acceptable) < 2:
        raise DatasetError(f"{sid}: ambiguous scenarios need 2+ acceptable categories.")
    if not isinstance(expected.get("relevant_sources", []), list):
        raise DatasetError(f"{sid}: 'relevant_sources' must be a list.")
    root_cause = expected.get("root_cause")
    if root_cause is not None:
        groups = root_cause.get("keywords") if isinstance(root_cause, dict) else None
        if (
            not isinstance(groups, list) or not groups
            or not all(isinstance(g, list) and g and all(isinstance(t, str) for t in g)
                       for g in groups)
        ):
            raise DatasetError(f"{sid}: root_cause.keywords must be a list of term lists.")


def load_dataset(path: Path | str = DATASET_PATH) -> dict:
    """Load, validate and return the dataset (with ``path`` and ``sha256``)."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if parse_timestamp(str(data.get("base_time", ""))) is None:
        raise DatasetError("Dataset needs an ISO 'base_time'.")
    scenarios = data.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise DatasetError("Dataset needs a non-empty 'scenarios' list.")
    ids = [scenario.get("id") for scenario in scenarios]
    if len(ids) != len(set(ids)):
        raise DatasetError("Scenario ids must be unique.")
    for scenario in scenarios:
        _validate_scenario(scenario)
    data["path"] = str(path)
    data["sha256"] = file_sha256(path)
    return data


def scenario_log_lines(scenario: dict, dataset: dict) -> list[str]:
    """Expand a scenario's events into timestamped log lines."""
    base = parse_timestamp(dataset["base_time"])
    service = scenario.get("service") or dataset.get("service", "payment-api")
    lines = []
    for offset, level, message in sorted(scenario["events"], key=lambda e: e[0]):
        timestamp = (base + timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f"{timestamp} {level} {service} {message}")
    return lines


def coverage(dataset: dict) -> dict:
    """Count scenarios per label so dataset gaps are visible."""
    per_category = {category: 0 for category in CATEGORIES}
    positives = negatives = ambiguous = with_root_cause = 0
    for scenario in dataset["scenarios"]:
        expected = scenario["expected"]
        if not expected["incident"]:
            negatives += 1
            continue
        positives += 1
        per_category[expected["category"]] += 1
        ambiguous += bool(expected.get("ambiguous"))
        with_root_cause += expected.get("root_cause") is not None
    return {
        "scenarios": len(dataset["scenarios"]),
        "incident_scenarios": positives,
        "no_incident_scenarios": negatives,
        "ambiguous_scenarios": ambiguous,
        "scenarios_with_root_cause_label": with_root_cause,
        "per_category": per_category,
    }


def load_mock_responses(path: Path | str = MOCK_RESPONSES_PATH) -> dict:
    """Load hand-written mock LLM responses keyed by scenario id."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    responses = data.get("responses")
    if not isinstance(responses, dict):
        raise DatasetError("Mock file needs a 'responses' object.")
    for sid, entry in responses.items():
        if not isinstance(entry, dict) or (
            "response" not in entry and "raw_response" not in entry
        ):
            raise DatasetError(f"{sid}: mock needs 'response' or 'raw_response'.")
    data["path"] = str(path)
    data["sha256"] = file_sha256(path)
    return data
