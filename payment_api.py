
"""Simulated external payment service for incident monitoring."""

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from incident_copilot.log_files import (
    SafeRotatingFileHandler,
    payment_log_file,
    rotation_settings,
    tail_lines,
)
from incident_copilot.security import (
    API_TOKEN_ENV,
    bearer_token,
    env_flag,
    get_api_token,
    secrets_match,
)

# Same .env as the dashboard (IRC_API_TOKEN etc.); real environment wins.
load_dotenv()


# Logs go to IRC_LOG_DIR (default <project>/data/logs).
LOG_FILE = payment_log_file()
LOG_DIR = LOG_FILE.parent
LOG_DIR.mkdir(parents=True, exist_ok=True)

# Use UTC timestamps so the incident detector can parse them.
class UTCFormatter(logging.Formatter):
    converter = time.gmtime


formatter = UTCFormatter(
    fmt="%(asctime)sZ %(levelname)s payment-api %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)

# Bounded retention: rotate at IRC_LOG_ROTATE_BYTES (default 5 MiB) and keep
# IRC_LOG_BACKUP_COUNT (default 3) older files; 0 bytes disables rotation.
_rotate_bytes, _backup_count = rotation_settings()
file_handler = SafeRotatingFileHandler(
    LOG_FILE,
    maxBytes=_rotate_bytes,
    backupCount=_backup_count,
    encoding="utf-8",
)
file_handler.setFormatter(formatter)

logger = logging.getLogger("payment_api")
logger.setLevel(logging.INFO)
logger.handlers.clear()
logger.addHandler(file_handler)
logger.propagate = False

app = FastAPI(
    title="Simulated Payment Service",
    description="A demo API that generates logs for incident monitoring.",
    version="1.0.0",
)


Scenario = Literal[
    "none",
    "db_timeout",
    "latency_spike",
    "dependency_failure",
]

# Simulated delay used by the latency_spike scenario. The request really
# waits this long, so the logged latency_ms is measured, not invented.
LATENCY_SPIKE_SECONDS = float(os.getenv("IRC_SIMULATED_LATENCY_SECONDS", "1.5"))


# GET /logs bounds: default and maximum lines per response, and the most
# bytes read from the end of the log file for one response.
LOGS_DEFAULT_LINES = 1000
LOGS_MAX_LINES_DEFAULT = 5000
LOGS_MAX_BYTES_DEFAULT = 2 * 1024 * 1024


def _env_positive_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value >= 1 else default


def require_api_token(
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    """Allow the request only with the configured token.

    Fails closed: without a usable ``IRC_API_TOKEN`` the protected endpoints
    are disabled (503). The token is accepted as ``Authorization: Bearer``
    or ``X-API-Key`` and never in the URL, so it cannot end up in access logs.
    """
    expected = get_api_token()
    if expected is None:
        raise HTTPException(
            status_code=503,
            detail=f"Endpoint disabled: {API_TOKEN_ENV} is not configured "
            "(at least 16 characters).",
        )
    provided = bearer_token(authorization) or x_api_key
    if not secrets_match(provided, expected):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid API token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_token_for_payments(
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    """``POST /payments`` is open unless ``IRC_PAYMENTS_REQUIRE_TOKEN`` is
    true (recommended for public deployments: anonymous traffic would
    otherwise write logs and trigger incidents)."""
    if env_flag("IRC_PAYMENTS_REQUIRE_TOKEN"):
        require_api_token(authorization, x_api_key)


class PaymentRequest(BaseModel):
    amount: float = Field(gt=0, le=1_000_000)
    simulate_failure: bool = False
    scenario: Scenario = "none"


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


@app.get("/health")
def health():
    return {"status": "healthy", "service": "payment-api"}


@app.get(
    "/logs",
    response_class=PlainTextResponse,
    dependencies=[Depends(require_api_token)],
)
def read_logs(
    lines: Annotated[int, Query(ge=1, description="Most recent lines to return")]
    = LOGS_DEFAULT_LINES,
):
    """Return the most recent log lines as plain text (token required)."""
    max_lines = _env_positive_int("IRC_LOGS_MAX_LINES", LOGS_MAX_LINES_DEFAULT)
    if lines > max_lines:
        raise HTTPException(
            status_code=422,
            detail=f"lines must be at most {max_lines}.",
        )
    max_bytes = _env_positive_int("IRC_LOGS_MAX_BYTES", LOGS_MAX_BYTES_DEFAULT)
    # Continues into payment_api.log.1, .2 ... right after a rotation.
    selected, truncated = tail_lines(LOG_FILE, lines, max_bytes)
    body = "\n".join(selected) + ("\n" if selected else "")
    return PlainTextResponse(
        body,
        headers={
            "Cache-Control": "no-store",
            "X-Log-Lines": str(len(selected)),
            "X-Log-Truncated": "true" if truncated else "false",
        },
    )


@app.post("/payments", dependencies=[Depends(require_token_for_payments)])
def create_payment(payment: PaymentRequest):
    """Process a simulated payment.

    Every injected failure carries ``reason=simulated_failure`` so the
    provenance classifier can distinguish it from other evidence;
    ``scenario=`` identifies which failure mode was injected.
    """
    request_id = str(uuid.uuid4())
    started = time.perf_counter()

    if payment.scenario == "db_timeout":
        logger.error(
            "database connection timeout status=500 route=/payments "
            "request_id=%s reason=simulated_failure scenario=db_timeout "
            "latency_ms=%.0f amount=%.2f",
            request_id,
            _elapsed_ms(started),
            payment.amount,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "message": "Simulated database connection timeout",
                "request_id": request_id,
            },
        )

    if payment.scenario == "dependency_failure":
        logger.error(
            "upstream fraud-check dependency timed out status=504 "
            "route=/payments request_id=%s reason=simulated_failure "
            "scenario=dependency_failure latency_ms=%.0f amount=%.2f",
            request_id,
            _elapsed_ms(started),
            payment.amount,
        )
        raise HTTPException(
            status_code=504,
            detail={
                "message": "Simulated upstream dependency timeout",
                "request_id": request_id,
            },
        )

    if payment.scenario == "latency_spike":
        time.sleep(LATENCY_SPIKE_SECONDS)
        logger.warning(
            "request completed slowly status=200 route=/payments "
            "request_id=%s reason=simulated_failure scenario=latency_spike "
            "latency_ms=%.0f amount=%.2f",
            request_id,
            _elapsed_ms(started),
            payment.amount,
        )
        return {
            "status": "success",
            "service": "payment-api",
            "request_id": request_id,
            "amount": payment.amount,
        }

    if payment.simulate_failure:
        logger.error(
            "request failed status=500 route=/payments "
            "request_id=%s reason=simulated_failure latency_ms=%.0f "
            "amount=%.2f",
            request_id,
            _elapsed_ms(started),
            payment.amount,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "message": "Simulated payment failure",
                "request_id": request_id,
            },
        )

    logger.info(
        "request completed status=200 route=/payments "
        "request_id=%s latency_ms=%.0f amount=%.2f",
        request_id,
        _elapsed_ms(started),
        payment.amount,
    )

    return {
        "status": "success",
        "service": "payment-api",
        "request_id": request_id,
        "amount": payment.amount,
    }


@app.post("/demo/failure", dependencies=[Depends(require_api_token)])
def generate_demo_failure():
    """Generate one intentional error for monitoring tests (token required)."""
    request_id = str(uuid.uuid4())

    logger.error(
        "request failed status=500 route=/demo/failure "
        "request_id=%s reason=demo_failure",
        request_id,
    )

    raise HTTPException(
        status_code=500,
        detail={
            "message": "Intentional demo failure",
            "request_id": request_id,
        },
    )
