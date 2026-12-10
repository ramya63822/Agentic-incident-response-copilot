import logging

import pytest
from fastapi.testclient import TestClient

import payment_api


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


@pytest.fixture
def client(monkeypatch):
    """API client whose logs are captured in memory, not data/logs."""
    handler = ListHandler()
    monkeypatch.setattr(payment_api.logger, "handlers", [handler])
    monkeypatch.setattr(payment_api, "LATENCY_SPIKE_SECONDS", 0.0)
    return TestClient(payment_api.app), handler


def test_successful_payment_logs_latency(client):
    api, handler = client

    response = api.post("/payments", json={"amount": 10})

    assert response.status_code == 200
    assert "status=200" in handler.records[-1]
    assert "latency_ms=" in handler.records[-1]


def test_original_simulated_failure_still_works(client):
    api, handler = client

    response = api.post(
        "/payments", json={"amount": 10, "simulate_failure": True}
    )

    assert response.status_code == 500
    assert "reason=simulated_failure" in handler.records[-1]


@pytest.mark.parametrize(
    "scenario,status,keyword",
    [
        ("db_timeout", 500, "database connection timeout"),
        ("dependency_failure", 504, "timed out"),
        ("latency_spike", 200, "completed slowly"),
    ],
)
def test_scenarios_are_marked_as_simulated(client, scenario, status, keyword):
    api, handler = client

    response = api.post(
        "/payments", json={"amount": 10, "scenario": scenario}
    )

    assert response.status_code == status
    message = handler.records[-1]
    assert keyword in message
    assert "reason=simulated_failure" in message
    assert f"scenario={scenario}" in message


def test_unknown_scenario_rejected(client):
    api, _ = client

    response = api.post("/payments", json={"amount": 10, "scenario": "boom"})

    assert response.status_code == 422
