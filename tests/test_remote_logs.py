"""Reading payment-API logs over HTTP (IRC_PAYMENT_LOG_URL)."""

import logging
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import URLError

import pytest
import uvicorn

import payment_api
from incident_copilot import monitor

TOKEN = "remote-token-0123456789abcdef"


# ------------------------------------------------------------- local behaviour


def test_local_file_behaviour_unchanged_without_url(tmp_path, monkeypatch):
    log_file = tmp_path / "payment_api.log"
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", log_file)

    assert monitor.load_payment_api_logs() == ""
    log_file.write_text("a\nb\n", encoding="utf-8")
    assert monitor.load_payment_api_logs() == "a\nb\n"
    assert monitor.payment_log_source() == f"local file {log_file}"


def test_blank_url_means_local_file(tmp_path, monkeypatch):
    log_file = tmp_path / "payment_api.log"
    log_file.write_text("local\n", encoding="utf-8")
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", log_file)
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", "   ")

    assert monitor.load_payment_api_logs() == "local\n"


# ------------------------------------------------------------- configuration errors


@pytest.mark.parametrize(
    "url,message",
    [
        ("ftp://logs.example.com/logs", r"must be an http\(s\) URL"),
        ("not a url", r"must be an http\(s\) URL"),
        ("https://user:secret@logs.example.com/logs", "must not contain credentials"),
        ("http://logs.example.com/logs", "Refusing to send the API token over plain HTTP"),
    ],
)
def test_unsafe_or_invalid_urls_are_refused(monkeypatch, url, message):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", url)

    with pytest.raises(monitor.LogSourceError, match=message) as error:
        monitor.load_payment_api_logs()

    assert "secret" not in str(error.value)
    assert TOKEN not in str(error.value)


def test_missing_token_is_reported(monkeypatch):
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", "https://logs.example.com/logs")

    with pytest.raises(monitor.LogSourceError, match="IRC_API_TOKEN is missing"):
        monitor.load_payment_api_logs()


def test_source_description_hides_credentials_and_query(monkeypatch):
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", "https://u:p@api.example.com:8443/logs?lines=5")

    assert monitor.payment_log_source() == "HTTP https://api.example.com:8443/logs"


# ------------------------------------------------------------- fake opener


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, body=b"", error=None):
        self.body, self.error, self.requests = body, error, []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error
        return FakeResponse(self.body)


def test_token_sent_as_unredirected_bearer_header(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_PAYMENT_LOG_TIMEOUT_SECONDS", "2.5")
    opener = FakeOpener(b"line-1\nline-2\n")

    text = monitor.fetch_remote_logs("https://api.example.com/logs?lines=50", opener)

    request, timeout = opener.requests[0]
    assert text == "line-1\nline-2\n"
    assert timeout == 2.5
    assert request.get_method() == "GET"
    # Unredirected headers are never copied to a redirect target.
    assert request.unredirected_hdrs["Authorization"] == f"Bearer {TOKEN}"
    assert "Authorization" not in request.headers


def test_oversized_response_is_rejected(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_PAYMENT_LOG_MAX_BYTES", "10")

    with pytest.raises(monitor.LogSourceError, match="exceeded 10 bytes"):
        monitor.fetch_remote_logs("https://api.example.com/logs", FakeOpener(b"x" * 11))
    assert monitor.fetch_remote_logs(
        "https://api.example.com/logs", FakeOpener(b"x" * 10)
    ) == "x" * 10


def test_network_errors_become_log_source_errors(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    for error in (URLError("connection refused"), TimeoutError("timed out")):
        with pytest.raises(monitor.LogSourceError, match="Could not reach") as raised:
            monitor.fetch_remote_logs("https://api.example.com/logs", FakeOpener(error=error))
        assert TOKEN not in str(raised.value)


def test_plain_http_allowed_for_loopback_and_private_network_opt_in(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    assert monitor.fetch_remote_logs("http://127.0.0.1:8000/logs", FakeOpener(b"ok")) == "ok"
    assert monitor.fetch_remote_logs("http://localhost:8000/logs", FakeOpener(b"ok")) == "ok"

    monkeypatch.setenv("IRC_ALLOW_INSECURE_LOG_URL", "true")
    assert monitor.fetch_remote_logs("http://payment-api:8000/logs", FakeOpener(b"ok")) == "ok"


# ------------------------------------------------------------- real HTTP


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def live_payment_api(tmp_path, monkeypatch):
    """Serve payment_api over real HTTP on a free local port."""
    log_file = tmp_path / "payment_api.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(payment_api.formatter)
    monkeypatch.setattr(payment_api, "LOG_FILE", log_file)
    monkeypatch.setattr(payment_api.logger, "handlers", [handler])
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(payment_api.app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}", log_file
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        handler.close()


def test_end_to_end_remote_logs_feed_incident_detection(live_payment_api, monkeypatch):
    from urllib.request import Request, urlopen

    base_url, _ = live_payment_api
    for _ in range(3):
        request = Request(
            f"{base_url}/payments",
            data=b'{"amount": 5, "scenario": "db_timeout"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(Exception):  # HTTP 500 from the simulated failure
            urlopen(request, timeout=5)

    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", f"{base_url}/logs?lines=100")
    log_text = monitor.load_payment_api_logs()

    assert log_text.count("database connection timeout") == 3
    incident = monitor.check_for_incident_signals(log_text, lookback_seconds=300)
    assert incident is not None
    assert incident["technical_classification"]["category"] == "database_failure"


def test_end_to_end_wrong_token_is_reported_without_leaking(live_payment_api, monkeypatch):
    base_url, _ = live_payment_api
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", f"{base_url}/logs")
    # The dashboard has a different token than the API.
    monkeypatch.setattr(monitor, "get_api_token", lambda: "other-token-0123456789")

    with pytest.raises(monitor.LogSourceError, match="rejected the API token") as error:
        monitor.load_payment_api_logs()

    assert "other-token" not in str(error.value)
    assert TOKEN not in str(error.value)


def test_unreachable_endpoint_is_an_error_not_empty_logs(monkeypatch):
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", f"http://127.0.0.1:{_free_port()}/logs")
    monkeypatch.setenv("IRC_PAYMENT_LOG_TIMEOUT_SECONDS", "2")

    with pytest.raises(monitor.LogSourceError, match="Could not reach"):
        monitor.load_payment_api_logs()


class _RecordingHandler(BaseHTTPRequestHandler):
    seen_authorization = []
    redirect_to = ""

    def do_GET(self):  # noqa: N802 - http.server API
        type(self).seen_authorization.append(self.headers.get("Authorization"))
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("Location", type(self).redirect_to)
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"captured")

    def log_message(self, *args):
        pass


def test_redirects_are_refused_and_token_not_forwarded(monkeypatch):
    class Target(_RecordingHandler):
        seen_authorization = []

    class Origin(_RecordingHandler):
        seen_authorization = []

    target = HTTPServer(("127.0.0.1", 0), Target)
    origin = HTTPServer(("127.0.0.1", 0), Origin)
    Origin.redirect_to = f"http://127.0.0.1:{target.server_address[1]}/steal"
    for server in (target, origin):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    monkeypatch.setenv(
        "IRC_PAYMENT_LOG_URL", f"http://127.0.0.1:{origin.server_address[1]}/redirect"
    )
    try:
        with pytest.raises(monitor.LogSourceError, match="HTTP 302"):
            monitor.load_payment_api_logs()
    finally:
        for server in (target, origin):
            server.shutdown()
            server.server_close()

    assert Origin.seen_authorization == [f"Bearer {TOKEN}"]
    assert Target.seen_authorization == []
