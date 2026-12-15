"""Shared helpers for deployment access control.

* The payment API protects sensitive endpoints with a shared bearer token
  (``IRC_API_TOKEN``); the dashboard sends the same token when it reads logs
  over HTTP (``IRC_PAYMENT_LOG_URL``).
* The dashboard protects state-changing controls (incident actions, AI
  investigation, simulated remediation, evaluation runs) with an operator
  password (``IRC_OPERATOR_PASSWORD``).

Secret values are never logged, echoed in error messages or stored in the
database. Comparisons use :func:`hmac.compare_digest`.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

API_TOKEN_ENV = "IRC_API_TOKEN"
OPERATOR_PASSWORD_ENV = "IRC_OPERATOR_PASSWORD"
REQUIRE_OPERATOR_AUTH_ENV = "IRC_REQUIRE_OPERATOR_AUTH"
ALLOW_INSECURE_URL_ENV = "IRC_ALLOW_INSECURE_LOG_URL"

# Short shared secrets are easy to guess; treat them as not configured.
MIN_API_TOKEN_LENGTH = 16
MIN_OPERATOR_PASSWORD_LENGTH = 12

TRUE_VALUES = {"1", "true", "yes", "on"}


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in TRUE_VALUES


def secrets_match(provided: str | None, expected: str | None) -> bool:
    """Constant-time comparison; an empty expected value never matches."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


# ------------------------------------------------------------------ API token


def get_api_token() -> str | None:
    """Return the configured API token, or ``None`` if unset or too short."""
    token = (os.getenv(API_TOKEN_ENV) or "").strip()
    if len(token) < MIN_API_TOKEN_LENGTH:
        return None
    return token


def bearer_token(authorization: str | None) -> str | None:
    """Extract the token from an ``Authorization: Bearer <token>`` header."""
    if not authorization:
        return None
    scheme, _, value = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


# ------------------------------------------------------------------ URLs


def redact_url(url: str) -> str:
    """Return ``scheme://host[:port]/path`` without credentials or query."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "<invalid URL>"
    if not parts.scheme or not host:
        return "<invalid URL>"
    return f"{parts.scheme}://{host}{port}{parts.path}"


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def token_may_be_sent_to(url: str) -> bool:
    """A bearer token may only travel over HTTPS, to loopback, or when
    ``IRC_ALLOW_INSECURE_LOG_URL`` explicitly allows plain HTTP (for a
    private network between services)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    if parts.scheme == "https":
        return True
    if parts.scheme == "http":
        return is_loopback_host(host) or env_flag(ALLOW_INSECURE_URL_ENV)
    return False


# ------------------------------------------------------------------ operators

MODE_OPEN = "open"          # local development: no sign-in
MODE_PASSWORD = "password"  # sign-in with IRC_OPERATOR_PASSWORD
MODE_LOCKED = "locked"      # sign-in required but no usable password: no controls


@dataclass(frozen=True)
class OperatorAccess:
    mode: str
    reason: str = ""

    @property
    def requires_sign_in(self) -> bool:
        return self.mode != MODE_OPEN


def get_operator_access() -> OperatorAccess:
    """Decide how dashboard controls are protected.

    * ``IRC_OPERATOR_PASSWORD`` set (12+ characters): sign-in required.
    * Password unset/too short and ``IRC_REQUIRE_OPERATOR_AUTH`` true (the
      Docker image sets it): controls stay disabled (fail closed).
    * Neither: open, for local development only.
    """
    password = os.getenv(OPERATOR_PASSWORD_ENV) or ""
    if password:
        if len(password) >= MIN_OPERATOR_PASSWORD_LENGTH:
            return OperatorAccess(MODE_PASSWORD)
        return OperatorAccess(
            MODE_LOCKED,
            f"{OPERATOR_PASSWORD_ENV} is shorter than "
            f"{MIN_OPERATOR_PASSWORD_LENGTH} characters, so operator controls "
            "are disabled.",
        )
    if env_flag(REQUIRE_OPERATOR_AUTH_ENV):
        return OperatorAccess(
            MODE_LOCKED,
            f"{REQUIRE_OPERATOR_AUTH_ENV} is set but {OPERATOR_PASSWORD_ENV} is "
            "not configured, so operator controls are disabled.",
        )
    return OperatorAccess(MODE_OPEN)


# ------------------------------------------------------------------ viewers

VIEWER_PASSWORD_ENV = "IRC_VIEWER_PASSWORD"
DASHBOARD_ACCESS_ENV = "IRC_DASHBOARD_ACCESS"
ACCESS_PUBLIC = "public"    # anyone can view; controls need an operator
ACCESS_PRIVATE = "private"  # every page needs a viewer or operator sign-in

ROLE_OPERATOR = "operator"
ROLE_VIEWER = "viewer"


def dashboard_access() -> str:
    """``IRC_DASHBOARD_ACCESS``: ``public`` (default when unset, for local
    development) or ``private``. Any other value counts as private."""
    raw = (os.getenv(DASHBOARD_ACCESS_ENV) or "").strip().lower()
    if not raw or raw == ACCESS_PUBLIC:
        return ACCESS_PUBLIC
    return ACCESS_PRIVATE


def _usable_viewer_password() -> str | None:
    password = os.getenv(VIEWER_PASSWORD_ENV) or ""
    return password if len(password) >= MIN_OPERATOR_PASSWORD_LENGTH else None


def role_for_password(candidate: str | None) -> str | None:
    """Role granted by a password: operator, viewer or none."""
    if verify_operator_password(candidate):
        return ROLE_OPERATOR
    if secrets_match(candidate, _usable_viewer_password()):
        return ROLE_VIEWER
    return None


def role_credential_fingerprint(role: str) -> str | None:
    """Fingerprint of the password currently configured for ``role``."""
    if role == ROLE_OPERATOR:
        return operator_credential_fingerprint()
    password = _usable_viewer_password()
    if role != ROLE_VIEWER or not password:
        return None
    return hashlib.sha256(b"irc-viewer:" + password.encode("utf-8")).hexdigest()


def any_sign_in_configured() -> bool:
    return (
        get_operator_access().mode == MODE_PASSWORD
        or _usable_viewer_password() is not None
    )


def verify_operator_password(candidate: str | None) -> bool:
    if get_operator_access().mode != MODE_PASSWORD:
        return False
    return secrets_match(candidate, os.getenv(OPERATOR_PASSWORD_ENV))


def operator_credential_fingerprint() -> str | None:
    """Fingerprint of the current password, kept in the session so that a
    rotated password signs existing sessions out. Not reversible."""
    password = os.getenv(OPERATOR_PASSWORD_ENV) or ""
    if not password:
        return None
    return hashlib.sha256(b"irc-operator:" + password.encode("utf-8")).hexdigest()
