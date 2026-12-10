"""Configuration helpers.

Secrets and tunable thresholds are loaded from environment variables
(optionally via a local ``.env`` file). Secret values are never logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"


def get_openai_api_key() -> str | None:
    """Return the API key if configured; do not print or log its value.

    Retained for backward compatibility. The investigation workflow uses
    ``GROQ_API_KEY``; this helper is not used by the current pipeline.
    """
    return os.getenv("OPENAI_API_KEY")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {value}")
    return value


def _env_float(
    name: str,
    default: float,
    minimum: float,
    maximum: float | None = None,
) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        raise ValueError(f"{name} must be {bounds}, got {value}")
    return value


@dataclass(frozen=True)
class DetectionSettings:
    """Thresholds used by the multi-signal incident detector.

    Defaults reproduce the original prototype behaviour
    (3 errors within 60 seconds, 30-second recovery).
    """

    error_threshold: int = 3
    error_window_seconds: int = 60
    lookback_seconds: int = 60
    latency_threshold_ms: float = 1000.0
    latency_breach_count: int = 3
    error_rate_threshold: float = 0.5
    error_rate_min_requests: int = 6
    recovery_after_seconds: int = 30
    correlation_window_seconds: int = 300
    max_evidence_lines: int = 50

    def __post_init__(self) -> None:
        for name in (
            "error_threshold",
            "error_window_seconds",
            "lookback_seconds",
            "latency_breach_count",
            "error_rate_min_requests",
            "recovery_after_seconds",
            "correlation_window_seconds",
            "max_evidence_lines",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.latency_threshold_ms <= 0:
            raise ValueError("latency_threshold_ms must be positive")
        if not 0 < self.error_rate_threshold <= 1:
            raise ValueError("error_rate_threshold must be in (0, 1]")


def get_detection_settings() -> DetectionSettings:
    """Build detection settings from ``IRC_*`` environment variables."""
    defaults = DetectionSettings()
    return DetectionSettings(
        error_threshold=_env_int("IRC_ERROR_THRESHOLD", defaults.error_threshold),
        error_window_seconds=_env_int(
            "IRC_ERROR_WINDOW_SECONDS", defaults.error_window_seconds
        ),
        lookback_seconds=_env_int("IRC_LOOKBACK_SECONDS", defaults.lookback_seconds),
        latency_threshold_ms=_env_float(
            "IRC_LATENCY_THRESHOLD_MS", defaults.latency_threshold_ms, minimum=1
        ),
        latency_breach_count=_env_int(
            "IRC_LATENCY_BREACH_COUNT", defaults.latency_breach_count
        ),
        error_rate_threshold=_env_float(
            "IRC_ERROR_RATE_THRESHOLD",
            defaults.error_rate_threshold,
            minimum=0.01,
            maximum=1.0,
        ),
        error_rate_min_requests=_env_int(
            "IRC_ERROR_RATE_MIN_REQUESTS", defaults.error_rate_min_requests
        ),
        recovery_after_seconds=_env_int(
            "IRC_RECOVERY_AFTER_SECONDS", defaults.recovery_after_seconds
        ),
        correlation_window_seconds=_env_int(
            "IRC_CORRELATION_WINDOW_SECONDS", defaults.correlation_window_seconds
        ),
        max_evidence_lines=_env_int(
            "IRC_MAX_EVIDENCE_LINES", defaults.max_evidence_lines
        ),
    )


def get_groq_model() -> str:
    """Return the configured Groq model name."""
    return os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)
