import pytest

from incident_copilot.config import DetectionSettings, get_detection_settings


def test_default_settings_match_original_prototype(monkeypatch):
    for name in ("IRC_ERROR_THRESHOLD", "IRC_ERROR_WINDOW_SECONDS",
                 "IRC_RECOVERY_AFTER_SECONDS"):
        monkeypatch.delenv(name, raising=False)

    settings = get_detection_settings()

    assert settings.error_threshold == 3
    assert settings.error_window_seconds == 60
    assert settings.recovery_after_seconds == 30


def test_settings_read_environment(monkeypatch):
    monkeypatch.setenv("IRC_ERROR_THRESHOLD", "5")
    monkeypatch.setenv("IRC_LATENCY_THRESHOLD_MS", "750")
    monkeypatch.setenv("IRC_ERROR_RATE_THRESHOLD", "0.25")

    settings = get_detection_settings()

    assert settings.error_threshold == 5
    assert settings.latency_threshold_ms == 750
    assert settings.error_rate_threshold == 0.25


@pytest.mark.parametrize(
    "name,value",
    [
        ("IRC_ERROR_THRESHOLD", "0"),
        ("IRC_ERROR_THRESHOLD", "abc"),
        ("IRC_ERROR_RATE_THRESHOLD", "1.5"),
    ],
)
def test_invalid_environment_values_are_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError):
        get_detection_settings()


def test_dataclass_validation():
    with pytest.raises(ValueError):
        DetectionSettings(error_rate_threshold=0)
