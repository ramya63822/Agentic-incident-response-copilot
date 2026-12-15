"""Authentication and bounds of the payment API's sensitive endpoints."""

import logging

import pytest
from fastapi.testclient import TestClient

import payment_api

TOKEN = "test-token-0123456789abcdef"


class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


@pytest.fixture
def log_file(tmp_path, monkeypatch):
    path = tmp_path / "payment_api.log"
    monkeypatch.setattr(payment_api, "LOG_FILE", path)
    return path


@pytest.fixture
def api(monkeypatch):
    handler = ListHandler()
    monkeypatch.setattr(payment_api.logger, "handlers", [handler])
    return TestClient(payment_api.app), handler


def auth(token=TOKEN):
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------- fail closed


@pytest.mark.parametrize("method,path", [("get", "/logs"), ("post", "/demo/failure")])
def test_protected_endpoints_disabled_without_configured_token(api, method, path):
    client, handler = api

    response = getattr(client, method)(path, headers=auth())

    assert response.status_code == 503
    assert "IRC_API_TOKEN is not configured" in response.json()["detail"]
    assert handler.records == []  # /demo/failure wrote nothing


def test_too_short_token_counts_as_not_configured(api, monkeypatch):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", "short")

    assert client.get("/logs", headers=auth("short")).status_code == 503


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-token-0123456789"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": "Bearer "},
        {"X-API-Key": "wrong"},
    ],
    ids=["missing", "wrong", "wrong-scheme", "empty", "wrong-api-key"],
)
@pytest.mark.parametrize("method,path", [("get", "/logs"), ("post", "/demo/failure")])
def test_protected_endpoints_reject_bad_credentials(
    api, monkeypatch, log_file, headers, method, path
):
    client, handler = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    response = getattr(client, method)(path, headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert TOKEN not in response.text
    assert handler.records == []


def test_token_in_query_string_is_not_accepted(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    assert client.get(f"/logs?token={TOKEN}").status_code == 401
    assert client.get(f"/logs?api_key={TOKEN}").status_code == 401


def test_demo_failure_with_token_still_logs_demo_failure(api, monkeypatch):
    client, handler = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    response = client.post("/demo/failure", headers=auth())

    assert response.status_code == 500
    assert "reason=demo_failure" in handler.records[-1]


def test_x_api_key_header_is_accepted(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    log_file.write_text("line\n", encoding="utf-8")

    assert client.get("/logs", headers={"X-API-Key": TOKEN}).status_code == 200


# ------------------------------------------------------------- open endpoints


def test_health_and_payments_stay_open_by_default(api, monkeypatch):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    assert client.get("/health").status_code == 200
    assert client.post("/payments", json={"amount": 10}).status_code == 200


def test_payments_can_require_the_token(api, monkeypatch):
    client, handler = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_PAYMENTS_REQUIRE_TOKEN", "true")

    assert client.post("/payments", json={"amount": 10}).status_code == 401
    assert handler.records == []
    assert client.post("/payments", json={"amount": 10}, headers=auth()).status_code == 200
    assert client.get("/health").status_code == 200


# ------------------------------------------------------------- GET /logs


def _write_lines(path, count, width=0):
    lines = [f"2026-12-14T10:00:{i % 60:02d}Z INFO payment-api line-{i}" + "x" * width
             for i in range(count)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def test_logs_returns_most_recent_lines_as_plain_text(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    lines = _write_lines(log_file, 50)

    response = client.get("/logs?lines=10", headers=auth())

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-log-lines"] == "10"
    assert response.headers["x-log-truncated"] == "false"
    assert response.text.splitlines() == lines[-10:]


def test_logs_default_returns_whole_small_file(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    lines = _write_lines(log_file, 5)

    response = client.get("/logs", headers=auth())

    assert response.text.splitlines() == lines


def test_logs_missing_file_returns_empty_body(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    response = client.get("/logs", headers=auth())

    assert response.status_code == 200
    assert response.text == ""
    assert response.headers["x-log-lines"] == "0"


@pytest.mark.parametrize("lines", ["0", "-1", "abc"])
def test_logs_rejects_invalid_line_counts(api, monkeypatch, log_file, lines):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    assert client.get(f"/logs?lines={lines}", headers=auth()).status_code == 422


def test_logs_line_count_is_capped(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_LOGS_MAX_LINES", "20")
    _write_lines(log_file, 50)

    rejected = client.get("/logs?lines=21", headers=auth())
    accepted = client.get("/logs?lines=20", headers=auth())

    assert rejected.status_code == 422
    assert "at most 20" in rejected.json()["detail"]
    assert len(accepted.text.splitlines()) == 20


def test_logs_byte_limit_drops_partial_and_older_lines(api, monkeypatch, log_file):
    client, _ = api
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_LOGS_MAX_BYTES", "1000")
    lines = _write_lines(log_file, 100, width=100)  # ~150 bytes per line

    response = client.get("/logs?lines=100", headers=auth())

    returned = response.text.splitlines()
    assert response.headers["x-log-truncated"] == "true"
    assert len(response.content) <= 1000
    assert 0 < len(returned) < 100
    assert returned == lines[-len(returned):]  # only whole, most recent lines
