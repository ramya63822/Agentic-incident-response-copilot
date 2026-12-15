"""Generate simulated payment traffic automatically.

Usage::

    python traffic_simulator.py                         # original pattern
    python traffic_simulator.py --scenario db_timeout
    python traffic_simulator.py --scenario latency_spike --interval 1
    python traffic_simulator.py --scenario mixed --count 40

Each cycle sends five successful requests followed by three requests
using the selected failure scenario. All failures are intentional and
marked ``reason=simulated_failure`` in the service logs.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import time
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dotenv import load_dotenv

from incident_copilot.security import get_api_token, token_may_be_sent_to

load_dotenv()

API_URL = os.getenv("IRC_PAYMENT_API_URL", "http://127.0.0.1:8000/payments")
INTERVAL_SECONDS = 2

# "simulated_failure" reproduces the original behaviour (simulate_failure=true).
SCENARIOS = (
    "simulated_failure",
    "db_timeout",
    "latency_spike",
    "dependency_failure",
    "mixed",
)
MIXED_ROTATION = ("db_timeout", "latency_spike", "dependency_failure")

SUCCESSES_PER_CYCLE = 5
FAILURES_PER_CYCLE = 3
CYCLE_LENGTH = SUCCESSES_PER_CYCLE + FAILURES_PER_CYCLE


def build_payload(request_number: int, scenario: str = "simulated_failure") -> dict:
    """Return the request body for a 1-based request number."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")

    position = (request_number - 1) % CYCLE_LENGTH
    payload: dict = {"amount": 500, "simulate_failure": False}

    if position < SUCCESSES_PER_CYCLE:
        return payload

    if scenario == "simulated_failure":
        payload["simulate_failure"] = True
        return payload

    if scenario == "mixed":
        cycle = (request_number - 1) // CYCLE_LENGTH
        payload["scenario"] = MIXED_ROTATION[cycle % len(MIXED_ROTATION)]
        return payload

    payload["scenario"] = scenario
    return payload


def build_headers(url: str = API_URL) -> dict:
    """Request headers; adds the API token (needed when the API sets
    ``IRC_PAYMENTS_REQUIRE_TOKEN``) only over HTTPS or to loopback."""
    headers = {"Content-Type": "application/json"}
    token = get_api_token()
    if token and token_may_be_sent_to(url):
        headers["Authorization"] = f"Bearer {token}"
    return headers


def send_payment(request_number: int, scenario: str = "simulated_failure") -> None:
    payload = build_payload(request_number, scenario)

    request = Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=build_headers(),
        method="POST",
    )

    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    label = payload.get("scenario") or (
        "simulated_failure" if payload["simulate_failure"] else "normal"
    )

    try:
        with urlopen(request, timeout=10) as response:
            print(
                f"[{timestamp}] Request #{request_number} ({label}): "
                f"SUCCESS (HTTP {response.status})"
            )

    except HTTPError as error:
        print(
            f"[{timestamp}] Request #{request_number} ({label}): "
            f"SIMULATED FAILURE (HTTP {error.code})"
        )

    except URLError as error:
        print(f"[{timestamp}] API connection failed: {error.reason}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="simulated_failure",
        help="Failure mode injected in each cycle (default: simulated_failure).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=INTERVAL_SECONDS,
        help="Seconds between requests.",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=None,
        help="Stop after this many requests (default: run until Ctrl+C).",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    print("Payment traffic simulator started.")
    print(
        f"Pattern: {SUCCESSES_PER_CYCLE} successes, then "
        f"{FAILURES_PER_CYCLE} intentional '{args.scenario}' failures."
    )
    print("Press Ctrl+C to stop.\n")

    numbers = (
        range(1, args.count + 1) if args.count else itertools.count(1)
    )

    try:
        for request_number in numbers:
            send_payment(request_number, args.scenario)
            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nTraffic simulator stopped.")
