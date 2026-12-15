"""Shared security helpers and credential handling in the traffic simulator."""

import pytest

import traffic_simulator
from incident_copilot import security

TOKEN = "sim-token-0123456789abcdef"


def test_secrets_match():
    assert security.secrets_match("abc", "abc")
    assert not security.secrets_match("abc", "abd")
    assert not security.secrets_match("", "")
    assert not security.secrets_match(None, "abc")
    assert not security.secrets_match("abc", None)


@pytest.mark.parametrize(
    "header,expected",
    [
        ("Bearer abc", "abc"),
        ("bearer  abc ", "abc"),
        ("Basic abc", None),
        ("Bearer", None),
        ("", None),
        (None, None),
    ],
)
def test_bearer_token(header, expected):
    assert security.bearer_token(header) == expected


def test_api_token_requires_minimum_length(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", "x" * 15)
    assert security.get_api_token() is None
    monkeypatch.setenv("IRC_API_TOKEN", " " + "x" * 16 + " ")
    assert security.get_api_token() == "x" * 16


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://user:pw@host.example:8443/logs?lines=5#x", "https://host.example:8443/logs"),
        ("http://127.0.0.1/logs", "http://127.0.0.1/logs"),
        ("nonsense", "<invalid URL>"),
        ("http://host:notaport/", "<invalid URL>"),
    ],
)
def test_redact_url(url, expected):
    assert security.redact_url(url) == expected


@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://api.example.com/logs", True),
        ("http://127.0.0.1:8000/logs", True),
        ("http://[::1]:8000/logs", True),
        ("http://localhost/logs", True),
        ("http://api.example.com/logs", False),
        ("http://10.0.0.5/logs", False),
        ("ftp://127.0.0.1/logs", False),
    ],
)
def test_token_may_be_sent_to(url, allowed):
    assert security.token_may_be_sent_to(url) is allowed


def test_insecure_opt_in(monkeypatch):
    monkeypatch.setenv("IRC_ALLOW_INSECURE_LOG_URL", "yes")
    assert security.token_may_be_sent_to("http://payment-api:8000/logs")
    assert not security.token_may_be_sent_to("ftp://payment-api/logs")


# ------------------------------------------------------------- traffic simulator


def test_simulator_sends_no_token_when_unset():
    assert traffic_simulator.build_headers("http://127.0.0.1:8000/payments") == {
        "Content-Type": "application/json"
    }


def test_simulator_sends_token_to_local_or_https(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    for url in ("http://127.0.0.1:8000/payments", "https://api.example.com/payments"):
        assert traffic_simulator.build_headers(url)["Authorization"] == f"Bearer {TOKEN}"


def test_simulator_never_sends_token_over_public_plain_http(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    assert "Authorization" not in traffic_simulator.build_headers(
        "http://api.example.com/payments"
    )
