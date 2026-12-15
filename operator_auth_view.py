"""Dashboard sign-in: who may view the dashboard and who may act in it.

Two independent settings (see :mod:`incident_copilot.security`):

* ``IRC_DASHBOARD_ACCESS=private`` puts every page behind a sign-in with
  the viewer password (read-only) or the operator password. ``public`` (the
  default when unset) lets anyone view.
* Operator controls (incident status/notes/assignment, AI investigation,
  simulated remediation, evaluation runs) need the operator password when
  ``IRC_OPERATOR_PASSWORD`` is set; with ``IRC_REQUIRE_OPERATOR_AUTH`` and no
  usable password they are disabled; with neither they are open (local
  development only).

Passwords are checked server-side. The session keeps only the role and a
non-reversible fingerprint of the password that granted it, so rotating a
password signs those sessions out. The attempt limit is per browser session:
it slows guessing in the UI but is no substitute for long random passwords.
"""

from __future__ import annotations

import os
import time

import streamlit as st

from incident_copilot.security import (
    ACCESS_PRIVATE,
    MODE_LOCKED,
    MODE_OPEN,
    ROLE_OPERATOR,
    ROLE_VIEWER,
    any_sign_in_configured,
    dashboard_access,
    get_operator_access,
    role_credential_fingerprint,
    role_for_password,
)

SESSION_KEY = "operator_auth"
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60
ROLE_PUBLIC = "public"  # unauthenticated viewer of a public dashboard

SIGN_IN_REQUIRED_MESSAGE = (
    "Operator sign-in required: sign in from the sidebar to change incidents, "
    "run AI investigations or approve simulated remediation."
)


def apply_streamlit_secrets() -> list[str]:
    """Copy root-level Streamlit secrets (``st.secrets``, e.g. Community
    Cloud's Secrets field) into environment variables that are not already
    set, because this project reads its settings with ``os.getenv``.

    Call it before importing ``incident_copilot`` modules: some read their
    paths at import time. Returns the names applied (never the values).
    """
    try:
        items = {key: st.secrets[key] for key in st.secrets}
    except Exception:  # noqa: BLE001 - no secrets file is the normal local case
        return []
    applied = []
    for key, value in items.items():
        if not isinstance(value, (str, int, float, bool)) or key in os.environ:
            continue
        os.environ[key] = str(value)
        applied.append(key)
    return applied


def _state() -> dict:
    return st.session_state.setdefault(
        SESSION_KEY,
        {"role": None, "fingerprint": None, "failures": 0, "locked_until": 0.0},
    )


def current_role() -> str | None:
    """Role of this session: operator, viewer, public or ``None`` (none:
    the dashboard is private and nobody has signed in)."""
    state = _state()
    role = state["role"]
    if role and state["fingerprint"] and state["fingerprint"] == role_credential_fingerprint(role):
        if role == ROLE_OPERATOR and get_operator_access().mode == MODE_LOCKED:
            return ROLE_VIEWER  # operator password became unusable
        return role
    if dashboard_access() == ACCESS_PRIVATE:
        return None
    return ROLE_OPERATOR if get_operator_access().mode == MODE_OPEN else ROLE_PUBLIC


def is_operator_authorized() -> bool:
    """True when controls may be used in this session (no UI output)."""
    return current_role() == ROLE_OPERATOR


def _sign_out() -> None:
    _state().update(role=None, fingerprint=None)
    st.rerun()


def _sign_in_form(container, form_key: str, label: str) -> None:
    """Password form shared by the page gate and the sidebar."""
    state = _state()
    now = time.monotonic()
    if state["locked_until"] > now:
        container.error(
            "Too many failed sign-in attempts. Try again in "
            f"{int(state['locked_until'] - now) + 1} s."
        )
        return

    with container.form(form_key):
        password = st.text_input(label, type="password")
        submitted = st.form_submit_button("Sign in")

    if not submitted:
        return
    role = role_for_password(password)
    if role:
        state.update(
            role=role,
            fingerprint=role_credential_fingerprint(role),
            failures=0,
            locked_until=0.0,
        )
        st.rerun()
    state["failures"] += 1
    if state["failures"] >= MAX_FAILED_ATTEMPTS:
        state["failures"] = 0
        state["locked_until"] = now + LOCKOUT_SECONDS
        st.rerun()  # replace the form with the lockout message now
    container.error("Incorrect password.")


def require_dashboard_access() -> None:
    """Stop the page unless this session may view it. Call on every page,
    right after ``st.set_page_config``."""
    if current_role() is not None:
        return
    gate = st.container(key="sign_in_gate")
    gate.title("🔒 Private dashboard")
    if not any_sign_in_configured():
        gate.error(
            "This dashboard is private (IRC_DASHBOARD_ACCESS=private), but "
            "neither IRC_OPERATOR_PASSWORD nor IRC_VIEWER_PASSWORD is "
            "configured, so nobody can sign in."
        )
        st.stop()
    gate.info("Sign in with the viewer or operator password to continue.")
    _sign_in_form(gate, "dashboard_sign_in", "Password")
    st.stop()


def render_operator_sign_in() -> bool:
    """Render the sidebar sign-in and return whether controls are allowed."""
    access = get_operator_access()
    sidebar = st.sidebar
    role = current_role()

    if role == ROLE_OPERATOR and access.mode == MODE_OPEN:
        sidebar.caption(
            "Operator sign-in is off (local development). Set "
            "IRC_OPERATOR_PASSWORD before exposing this dashboard."
        )
        return True

    if role == ROLE_OPERATOR:
        sidebar.success("Signed in as operator.")
        if sidebar.button("Sign out", key="operator_sign_out"):
            _sign_out()
        return True

    if role == ROLE_VIEWER:
        sidebar.info("Signed in as viewer (read-only).")
        if sidebar.button("Sign out", key="viewer_sign_out"):
            _sign_out()

    if access.mode == MODE_LOCKED:
        sidebar.warning(access.reason)
        return False

    _sign_in_form(sidebar, "operator_sign_in", "Operator password")
    return False
