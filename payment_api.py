
"""Simulated external payment service for incident monitoring."""

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


# Store logs inside the project.
BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "data" / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

LOG_FILE = LOG_DIR / "payment_api.log"

# Use UTC timestamps so the incident detector can parse them.
class UTCFormatter(logging.Formatter):
    converter = time.gmtime


formatter = UTCFormatter(
    fmt="%(asctime)sZ %(levelname)s payment-api %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)

file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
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


class PaymentRequest(BaseModel):
    amount: float = Field(gt=0, le=1_000_000)
    simulate_failure: bool = False
    scenario: Scenario = "none"


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


@app.get("/health")
def health():
    return {"status": "healthy", "service": "payment-api"}


@app.post("/payments")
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


@app.post("/demo/failure")
def generate_demo_failure():
    """Generate one intentional error for monitoring tests."""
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
