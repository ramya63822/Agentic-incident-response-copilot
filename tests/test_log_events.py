from incident_copilot.log_events import parse_log_line, parse_log_text


def test_parses_fields_and_properties():
    event = parse_log_line(
        "2026-10-27T10:00:01Z ERROR payment-api request failed "
        "status=500 latency_ms=1200 reason=simulated_failure"
    )

    assert event is not None
    assert event.service == "payment-api"
    assert event.is_error
    assert event.status_code == 500
    assert event.latency_ms == 1200
    assert event.fields["reason"] == "simulated_failure"


def test_malformed_lines_are_skipped_and_sorted():
    events = parse_log_text(
        "not a log line\n"
        "2026-10-27T10:00:05Z INFO svc b status=200\n"
        "2026-10-27T10:00:01Z INFO svc a status=200\n"
        "bad-timestamp INFO svc c\n"
    )

    assert [event.message for event in events] == [
        "a status=200",
        "b status=200",
    ]


def test_naive_timestamp_treated_as_utc():
    event = parse_log_line("2026-10-27T10:00:01 INFO svc ok")

    assert event is not None
    assert event.timestamp.tzinfo is not None
    assert event.status_code is None
    assert not event.is_request
