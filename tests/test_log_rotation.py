"""Bounded log retention and reading logs across rotated files."""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import payment_api
from incident_copilot import log_files, monitor

TOKEN = "rotation-token-0123456789abcdef"


def _line(i, level="INFO", message="request completed status=200 latency_ms=3"):
    return f"2026-12-14T10:{i // 60 % 60:02d}:{i % 60:02d}Z {level} payment-api {message} n={i}"


def _rotating_logger(path, max_bytes, backups):
    handler = log_files.SafeRotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger(f"rotation-test-{path}")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, handler


# ------------------------------------------------------------- configuration


def test_rotation_defaults_and_overrides(monkeypatch):
    assert log_files.rotation_settings() == (5 * 1024 * 1024, 3)
    monkeypatch.setenv("IRC_LOG_ROTATE_BYTES", "0")
    monkeypatch.setenv("IRC_LOG_BACKUP_COUNT", "7")
    assert log_files.rotation_settings() == (0, 7)
    monkeypatch.setenv("IRC_LOG_ROTATE_BYTES", "-5")
    monkeypatch.setenv("IRC_LOG_BACKUP_COUNT", "0")
    assert log_files.rotation_settings() == (5 * 1024 * 1024, 3)


def test_log_dir_is_configurable(monkeypatch, tmp_path):
    assert log_files.payment_log_file() == log_files.BASE_DIR / "data" / "logs" / "payment_api.log"
    monkeypatch.setenv("IRC_LOG_DIR", str(tmp_path))
    assert log_files.payment_log_file() == tmp_path / "payment_api.log"


def test_payment_api_uses_the_rotating_handler():
    assert isinstance(payment_api.file_handler, log_files.SafeRotatingFileHandler)
    assert payment_api.file_handler.maxBytes == log_files.DEFAULT_ROTATE_BYTES
    assert payment_api.file_handler.backupCount == log_files.DEFAULT_BACKUP_COUNT


# ------------------------------------------------------------- writer


def test_retention_is_bounded_and_newest_lines_are_kept(tmp_path):
    path = tmp_path / "payment_api.log"
    logger, handler = _rotating_logger(path, max_bytes=2000, backups=2)
    for i in range(500):
        logger.info(_line(i))
    handler.close()

    family = log_files.log_file_family(path)
    assert [p.name for p in family] == ["payment_api.log", "payment_api.log.1", "payment_api.log.2"]
    assert not (tmp_path / "payment_api.log.3").exists()
    assert all(p.stat().st_size <= 2000 for p in family)

    lines, truncated = log_files.tail_lines(path, 10_000, 10**6)
    numbers = [int(line.rsplit("n=", 1)[1]) for line in lines]
    assert numbers == list(range(numbers[0], 500))  # contiguous, in order, newest last
    assert truncated is False  # everything retained was returned


def test_rotation_disabled_keeps_one_file(tmp_path):
    path = tmp_path / "payment_api.log"
    logger, handler = _rotating_logger(path, max_bytes=0, backups=3)
    for i in range(200):
        logger.info(_line(i))
    handler.close()

    assert log_files.log_file_family(path) == [path]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 200


def test_failed_rollover_does_not_lose_records(tmp_path, monkeypatch):
    """Windows: rename fails while a reader holds the file open."""
    path = tmp_path / "payment_api.log"
    logger, handler = _rotating_logger(path, max_bytes=300, backups=2)

    def locked(source, dest):
        raise PermissionError("file in use by another process")

    monkeypatch.setattr(handler, "rotate", locked)
    errors = []
    monkeypatch.setattr(handler, "handleError", lambda record: errors.append(record))
    for i in range(20):
        logger.info(_line(i))
    monkeypatch.undo()  # rename works again: the next record rotates
    logger.info(_line(20))
    handler.close()

    assert errors == []
    lines, _ = log_files.tail_lines(path, 1000, 10**6)
    assert [int(line.rsplit("n=", 1)[1]) for line in lines] == list(range(21))
    assert (tmp_path / "payment_api.log.1").exists()


# ------------------------------------------------------------- readers


def _write(path, numbers):
    path.write_text("".join(_line(i) + "\n" for i in numbers), encoding="utf-8")


def test_tail_continues_into_rotated_file(tmp_path):
    path = tmp_path / "payment_api.log"
    _write(tmp_path / "payment_api.log.2", range(0, 10))
    _write(tmp_path / "payment_api.log.1", range(10, 20))
    _write(path, range(20, 23))

    lines, truncated = log_files.tail_lines(path, 8, 10**6)

    assert [int(x.rsplit("n=", 1)[1]) for x in lines] == list(range(15, 23))
    assert truncated is False


def test_tail_when_current_file_is_missing_right_after_rotation(tmp_path):
    path = tmp_path / "payment_api.log"
    _write(tmp_path / "payment_api.log.1", range(5))

    lines, _ = log_files.tail_lines(path, 3, 10**6)

    assert [int(x.rsplit("n=", 1)[1]) for x in lines] == [2, 3, 4]


def test_tail_byte_limit_spans_files_and_reports_truncation(tmp_path):
    path = tmp_path / "payment_api.log"
    _write(tmp_path / "payment_api.log.1", range(0, 50))
    _write(path, range(50, 52))
    current_bytes = path.stat().st_size

    lines, truncated = log_files.tail_lines(path, 1000, current_bytes + 300)

    numbers = [int(x.rsplit("n=", 1)[1]) for x in lines]
    assert truncated is True
    assert numbers[-2:] == [50, 51]
    assert numbers == list(range(numbers[0], 52))  # whole lines only, no gaps
    assert sum(len(x) + 1 for x in lines) <= current_bytes + 300


def test_tail_byte_limit_exactly_at_file_boundary(tmp_path):
    path = tmp_path / "payment_api.log"
    _write(tmp_path / "payment_api.log.1", range(0, 5))
    _write(path, range(5, 7))

    lines, truncated = log_files.tail_lines(path, 1000, path.stat().st_size)

    assert len(lines) == 2 and truncated is True


def test_tail_reads_across_block_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(log_files, "TAIL_BLOCK_BYTES", 64)
    path = tmp_path / "big.log"
    _write(path, range(300))

    lines, truncated = log_files.tail_lines(path, 123, 10**6)

    assert [int(x.rsplit("n=", 1)[1]) for x in lines] == list(range(177, 300))
    assert truncated is False


def test_tail_handles_missing_file_and_no_trailing_newline(tmp_path):
    path = tmp_path / "x.log"
    assert log_files.tail_lines(path, 5, 100) == ([], False)
    path.write_text("a\nb\nc", encoding="utf-8")
    assert log_files.tail_lines(path, 2, 1000) == (["b", "c"], False)
    assert log_files.tail_lines(path, 10, 1000) == (["a", "b", "c"], False)


# ------------------------------------------------------------- end to end


def _recent(seconds_ago, message):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return f"{stamp} ERROR payment-api {message}\n"


DB_ERROR = ("database connection timeout status=500 route=/payments "
            "reason=simulated_failure scenario=db_timeout latency_ms=4")


def test_monitor_detects_incident_split_across_rotation(tmp_path, monkeypatch):
    path = tmp_path / "payment_api.log"
    (tmp_path / "payment_api.log.1").write_text(
        _recent(5, DB_ERROR) + _recent(4, DB_ERROR), encoding="utf-8"
    )
    path.write_text(_recent(3, DB_ERROR), encoding="utf-8")
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", path)

    log_text = monitor.load_payment_api_logs()

    assert log_text.count("database connection timeout") == 3
    incident = monitor.check_for_incident_signals(log_text, lookback_seconds=60)
    assert incident is not None and incident["error_count"] == 3
    # Without reading the rotated file only one error would be visible.
    assert monitor.check_for_incident_signals(path.read_text(encoding="utf-8"),
                                              lookback_seconds=60) is None


def test_monitor_local_read_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / "payment_api.log"
    _write(path, range(100))
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", path)
    monkeypatch.setenv("IRC_MONITOR_MAX_LOG_LINES", "10")

    text = monitor.load_payment_api_logs()

    assert text.endswith("n=99\n")
    assert len(text.splitlines()) == 10


def test_logs_endpoint_reads_across_rotation(tmp_path, monkeypatch):
    path = tmp_path / "payment_api.log"
    monkeypatch.setattr(payment_api, "LOG_FILE", path)
    monkeypatch.setenv("IRC_API_TOKEN", TOKEN)
    logger, handler = _rotating_logger(path, max_bytes=1500, backups=3)
    monkeypatch.setattr(payment_api.logger, "handlers", [handler])
    client = TestClient(payment_api.app)
    for _ in range(30):
        assert client.post("/payments", json={"amount": 1}).status_code == 200
    handler.close()
    assert (tmp_path / "payment_api.log.1").exists()

    response = client.get("/logs?lines=25", headers={"Authorization": f"Bearer {TOKEN}"})

    lines = response.text.splitlines()
    assert response.status_code == 200
    assert len(lines) == 25
    assert all("request completed status=200" in line for line in lines)
    current_count = len(path.read_text(encoding="utf-8").splitlines())
    assert current_count < 25  # some of the 25 came from the rotated file
