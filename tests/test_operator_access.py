"""Operator sign-in protects the dashboard's state-changing controls."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from incident_copilot import incident_store, monitor, remediation_engine, security

ROOT = Path(__file__).resolve().parent.parent
APP_PATH = str(ROOT / "app.py")
EVALUATION_PAGE = str(ROOT / "pages" / "1_Evaluation.py")
PASSWORD = "correct horse battery staple"
ACTION = "recover_database_connectivity"


# ------------------------------------------------------------- access modes


def test_open_mode_without_configuration():
    assert security.get_operator_access().mode == security.MODE_OPEN


def test_password_mode(monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)

    assert security.get_operator_access().mode == security.MODE_PASSWORD
    assert security.verify_operator_password(PASSWORD)
    assert not security.verify_operator_password("wrong")
    assert not security.verify_operator_password("")
    assert not security.verify_operator_password(None)


def test_required_without_password_fails_closed(monkeypatch):
    monkeypatch.setenv("IRC_REQUIRE_OPERATOR_AUTH", "true")

    access = security.get_operator_access()

    assert access.mode == security.MODE_LOCKED
    assert "IRC_OPERATOR_PASSWORD" in access.reason
    assert not security.verify_operator_password("")


def test_short_password_fails_closed_without_revealing_it(monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", "short-pw")

    access = security.get_operator_access()

    assert access.mode == security.MODE_LOCKED
    assert "short-pw" not in access.reason
    assert not security.verify_operator_password("short-pw")


def test_fingerprint_changes_with_password_and_hides_it(monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    first = security.operator_credential_fingerprint()
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD + "!")

    assert first != security.operator_credential_fingerprint()
    assert PASSWORD not in first


# ------------------------------------------------------------- dashboard


@pytest.fixture
def recent_incident_log(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    lines = [
        f"{(now - timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%SZ')} "
        "ERROR payment-api database connection timeout status=500 "
        "reason=simulated_failure scenario=db_timeout latency_ms=5"
        for s in (3, 2, 1)
    ]
    log_file = tmp_path / "payment_api.log"
    log_file.write_text("\n".join(lines), encoding="utf-8")
    monkeypatch.setattr(monitor, "PAYMENT_LOG_FILE", log_file)
    return log_file


def _app_with_engineer():
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    incident_id = incident_store.list_incidents()[0]["id"]
    app.sidebar.text_input[0].input("mallory").run()
    return app, incident_id


def _keys(elements):
    return {element.key for element in elements}


def _assert_controls_hidden(app, incident_id):
    assert f"new_status_{incident_id}" not in _keys(app.selectbox)
    assert f"remediation_confirm_{incident_id}_{ACTION}" not in _keys(app.checkbox)
    investigate = app.button(key=f"investigate_{incident_id}")
    assert investigate.disabled
    assert any("Operator sign-in required" in i.value for i in app.info)


def test_anonymous_user_cannot_use_controls(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)

    app, incident_id = _app_with_engineer()

    assert not app.exception
    _assert_controls_hidden(app, incident_id)
    # Incidents remain visible read-only, with the recommendation text.
    assert "Recover database connectivity (simulated)" in " ".join(
        m.value for m in app.markdown
    )


def test_wrong_password_keeps_controls_locked(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    app, incident_id = _app_with_engineer()

    app.sidebar.text_input[1].input("guess")
    app.sidebar.button[0].click().run()

    assert any("Incorrect password" in e.value for e in app.sidebar.error)
    _assert_controls_hidden(app, incident_id)


def test_repeated_failures_lock_the_session(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    app, _ = _app_with_engineer()

    for _ in range(5):
        app.sidebar.text_input[1].input("guess")
        app.sidebar.button[0].click().run()

    assert any("Too many failed sign-in attempts" in e.value for e in app.sidebar.error)
    # The form is gone, so even the right password cannot be tried now.
    assert len(app.sidebar.text_input) == 1


def test_signed_in_operator_can_act_and_sign_out(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    app, incident_id = _app_with_engineer()

    app.sidebar.text_input[1].input(PASSWORD)
    app.sidebar.button[0].click().run()

    assert any("Signed in as operator" in s.value for s in app.sidebar.success)
    assert not app.button(key=f"investigate_{incident_id}").disabled
    app.checkbox(key=f"remediation_confirm_{incident_id}_{ACTION}").check()
    app.button(
        key=f"FormSubmitter:remediation_form_{incident_id}_{ACTION}-Approve"
    ).click().run()
    [record] = remediation_engine.list_remediations(incident_id)
    assert record["status"] == "approved" and record["decided_by"] == "mallory"

    app.button(key="operator_sign_out").click().run()

    _assert_controls_hidden(app, incident_id)
    # Execute/cancel buttons of the approved record are hidden as well.
    assert f"remediation_execute_{record['id']}" not in _keys(app.button)


def test_password_rotation_signs_sessions_out(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    app, incident_id = _app_with_engineer()
    app.sidebar.text_input[1].input(PASSWORD)
    app.sidebar.button[0].click().run()

    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD + " rotated")
    app.run()

    _assert_controls_hidden(app, incident_id)


def test_locked_mode_hides_controls(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_REQUIRE_OPERATOR_AUTH", "true")

    app, incident_id = _app_with_engineer()

    assert not app.exception
    assert any("IRC_OPERATOR_PASSWORD" in w.value for w in app.sidebar.warning)
    _assert_controls_hidden(app, incident_id)


def test_open_mode_keeps_local_development_workflow(isolated_db, recent_incident_log):
    app, incident_id = _app_with_engineer()

    assert f"new_status_{incident_id}" in _keys(app.selectbox)
    assert not app.button(key=f"investigate_{incident_id}").disabled
    assert any("Operator sign-in is off" in c.value for c in app.sidebar.caption)


def test_evaluation_run_requires_operator(isolated_db, monkeypatch, tmp_path):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    monkeypatch.setenv("IRC_EVALUATION_RESULTS_DIR", str(results_dir))

    app = AppTest.from_file(EVALUATION_PAGE, default_timeout=120)
    app.run()

    assert not app.exception
    assert any("to run the evaluation" in i.value for i in app.info)
    run = app.button(key="FormSubmitter:evaluation_controls-Run evaluation")
    assert run.disabled
    assert not list(results_dir.iterdir())


# ------------------------------------------------------------- log source failures


def test_unreachable_log_source_pauses_monitoring(isolated_db, monkeypatch):
    """An HTTP failure must not look like "no errors" and auto-recover
    open incidents."""
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    incident_store.record_incident({
        "service": "payment-api", "title": "DB errors", "severity": "High",
        "description": "x", "error_count": 3, "window_seconds": 60,
        "first_seen": old, "last_seen": old,
        "evidence": [f"{old} ERROR payment-api database connection timeout"],
    })
    monkeypatch.setenv("IRC_API_TOKEN", "dashboard-token-0123456789")
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", "http://127.0.0.1:9/logs")
    monkeypatch.setenv("IRC_PAYMENT_LOG_TIMEOUT_SECONDS", "2")

    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    assert not app.exception
    assert any("monitoring is paused" in e.value for e in app.error)
    assert all("dashboard-token" not in e.value for e in app.error)
    assert [i["status"] for i in incident_store.list_incidents()] == ["Active"]


def test_verification_reports_log_source_failure(isolated_db, recent_incident_log, monkeypatch):
    app, incident_id = _app_with_engineer()
    app.checkbox(key=f"remediation_confirm_{incident_id}_{ACTION}").check()
    app.button(
        key=f"FormSubmitter:remediation_form_{incident_id}_{ACTION}-Approve"
    ).click().run()
    [record] = remediation_engine.list_remediations(incident_id)
    app.button(key=f"remediation_execute_{record['id']}").click().run()

    monkeypatch.setenv("IRC_API_TOKEN", "dashboard-token-0123456789")
    monkeypatch.setenv("IRC_PAYMENT_LOG_URL", "http://127.0.0.1:9/logs")
    monkeypatch.setenv("IRC_PAYMENT_LOG_TIMEOUT_SECONDS", "2")
    app.run()
    app.button(key=f"remediation_verify_{record['id']}").click().run()

    assert not app.exception
    assert any("Could not reach log endpoint" in e.value for e in app.error)
    assert remediation_engine.get_remediation(record["id"])["verifications"] == []


# ------------------------------------------------------------- private dashboard

VIEWER_PASSWORD = "viewer password for reviewers"
ANALYTICS_PAGE = str(ROOT / "pages" / "2_Analytics.py")


def test_dashboard_access_modes(monkeypatch):
    assert security.dashboard_access() == security.ACCESS_PUBLIC
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "Private")
    assert security.dashboard_access() == security.ACCESS_PRIVATE
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "publc")  # typo fails closed
    assert security.dashboard_access() == security.ACCESS_PRIVATE


def test_role_for_password(monkeypatch):
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    monkeypatch.setenv("IRC_VIEWER_PASSWORD", VIEWER_PASSWORD)

    assert security.role_for_password(PASSWORD) == security.ROLE_OPERATOR
    assert security.role_for_password(VIEWER_PASSWORD) == security.ROLE_VIEWER
    assert security.role_for_password("nope") is None
    monkeypatch.setenv("IRC_VIEWER_PASSWORD", "short")
    assert security.role_for_password("short") is None


def _gate_sign_in(app, password):
    app.text_input[0].input(password)
    app.button[0].click().run()


def test_private_dashboard_shows_nothing_before_sign_in(
    isolated_db, recent_incident_log, monkeypatch
):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)

    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    assert not app.exception
    assert app.title[0].value == "🔒 Private dashboard"
    text = " ".join(m.value for m in app.markdown)
    assert "Incident History" not in text and "database connection timeout" not in text
    assert len(app.code) == 0
    # An anonymous visit does not even run monitoring or write incidents.
    assert incident_store.list_incidents() == []


def test_private_dashboard_without_passwords_fails_closed(isolated_db, monkeypatch):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")

    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    assert any("nobody can sign in" in e.value for e in app.error)
    assert len(app.text_input) == 0


def test_viewer_can_read_but_not_act(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    monkeypatch.setenv("IRC_VIEWER_PASSWORD", VIEWER_PASSWORD)
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    _gate_sign_in(app, VIEWER_PASSWORD)

    assert not app.exception
    [incident] = incident_store.list_incidents()
    assert "Incident History" in " ".join(s.value for s in app.subheader)
    assert any("Signed in as viewer" in i.value for i in app.sidebar.info)
    app.sidebar.text_input[0].input("viewer").run()
    _assert_controls_hidden(app, incident["id"])

    # The viewer can still upgrade to operator from the sidebar.
    app.sidebar.text_input[1].input(PASSWORD)
    app.sidebar.button(key="FormSubmitter:operator_sign_in-Sign in").click().run()
    assert f"new_status_{incident['id']}" in _keys(app.selectbox)


def test_operator_signs_in_at_the_gate(isolated_db, recent_incident_log, monkeypatch):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")
    monkeypatch.setenv("IRC_OPERATOR_PASSWORD", PASSWORD)
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()

    _gate_sign_in(app, "wrong password!!")
    assert any("Incorrect password" in e.value for e in app.error)
    _gate_sign_in(app, PASSWORD)

    [incident] = incident_store.list_incidents()
    app.sidebar.text_input[0].input("op").run()
    assert f"new_status_{incident['id']}" in _keys(app.selectbox)
    assert any("Signed in as operator" in s.value for s in app.sidebar.success)


def test_viewer_password_rotation_signs_viewers_out(isolated_db, monkeypatch):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")
    monkeypatch.setenv("IRC_VIEWER_PASSWORD", VIEWER_PASSWORD)
    app = AppTest.from_file(APP_PATH, default_timeout=120)
    app.run()
    _gate_sign_in(app, VIEWER_PASSWORD)
    assert app.title[0].value != "🔒 Private dashboard"

    monkeypatch.setenv("IRC_VIEWER_PASSWORD", VIEWER_PASSWORD + " v2")
    app.run()

    assert app.title[0].value == "🔒 Private dashboard"


@pytest.mark.parametrize("page", [ANALYTICS_PAGE, EVALUATION_PAGE], ids=["analytics", "evaluation"])
def test_other_pages_are_private_too(isolated_db, monkeypatch, page):
    monkeypatch.setenv("IRC_DASHBOARD_ACCESS", "private")
    monkeypatch.setenv("IRC_VIEWER_PASSWORD", VIEWER_PASSWORD)

    app = AppTest.from_file(page, default_timeout=120)
    app.run()

    assert not app.exception
    assert app.title[0].value == "🔒 Private dashboard"
    assert len(app.title) == 1

    _gate_sign_in(app, VIEWER_PASSWORD)
    assert app.title[0].value != "🔒 Private dashboard"


# ------------------------------------------------------------- Streamlit secrets


def test_streamlit_secrets_become_env_vars_without_overriding(monkeypatch):
    import operator_auth_view

    monkeypatch.setenv("GROQ_MODEL", "from-environment")
    monkeypatch.delenv("IRC_TEST_SECRET", raising=False)
    fake_st = type("FakeSt", (), {"secrets": {
        "IRC_TEST_SECRET": "s3cret-value",
        "GROQ_MODEL": "from-secrets",
        "IRC_TEST_NUMBER": 5,
        "section": {"nested": "ignored"},
    }})
    monkeypatch.setattr(operator_auth_view, "st", fake_st)
    monkeypatch.delenv("IRC_TEST_NUMBER", raising=False)

    applied = operator_auth_view.apply_streamlit_secrets()

    assert sorted(applied) == ["IRC_TEST_NUMBER", "IRC_TEST_SECRET"]
    import os
    assert os.environ["IRC_TEST_SECRET"] == "s3cret-value"
    assert os.environ["IRC_TEST_NUMBER"] == "5"
    assert os.environ["GROQ_MODEL"] == "from-environment"
    monkeypatch.delenv("IRC_TEST_SECRET")
    monkeypatch.delenv("IRC_TEST_NUMBER")


def test_missing_streamlit_secrets_are_ignored(monkeypatch):
    import operator_auth_view

    class NoSecrets:
        def __iter__(self):
            raise FileNotFoundError("No secrets found")

    monkeypatch.setattr(operator_auth_view, "st", type("FakeSt", (), {"secrets": NoSecrets()}))

    assert operator_auth_view.apply_streamlit_secrets() == []
