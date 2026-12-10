"""Structural safety guarantees of the remediation code."""

import ast
from pathlib import Path

import pytest

from incident_copilot import remediation_catalog as catalog
from incident_copilot import simulated_environment as sim
from incident_copilot.config import RemediationSettings, get_remediation_settings

ROOT = Path(__file__).resolve().parent.parent
REMEDIATION_FILES = [
    ROOT / "incident_copilot" / "remediation_engine.py",
    ROOT / "incident_copilot" / "remediation_catalog.py",
    ROOT / "incident_copilot" / "simulated_environment.py",
    ROOT / "remediation_view.py",
]
FORBIDDEN_MODULES = {
    "subprocess", "socket", "requests", "httpx", "urllib", "paramiko",
    "shutil", "ctypes", "multiprocessing", "groq", "openai",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "system", "popen",
                   "spawn", "execv", "kill"}


@pytest.mark.parametrize("path", REMEDIATION_FILES, ids=lambda p: p.name)
def test_no_command_execution_or_network_access(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names = {(node.module or "").split(".")[0]}
        else:
            names = set()
        assert not names & FORBIDDEN_MODULES, f"{path.name} imports {names}"
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            assert name not in FORBIDDEN_CALLS, f"{path.name} calls {name}"


def test_handlers_match_catalog_exactly():
    assert set(sim.ACTION_HANDLERS) == set(catalog.CATALOG)


def test_catalog_entries_are_simulated_and_complete():
    for action in catalog.CATALOG.values():
        assert action.simulated is True
        assert action.risk_level in catalog.RISK_LEVELS
        assert action.allowed_targets
        assert set(action.allowed_targets) <= set(sim.SIMULATED_COMPONENTS)
        assert action.risks and action.expected_outcome and action.preconditions


def test_unsafe_categories_have_no_action():
    for category in ("authentication_failure", "rate_limiting", "unknown"):
        assert catalog.actions_for_category(category) == []
        assert category in catalog.NO_ACTION_REASONS


def test_escalate_risk_caps_at_high():
    assert catalog.escalate_risk("Low") == "Medium"
    assert catalog.escalate_risk("Medium") == "High"
    assert catalog.escalate_risk("High") == "High"


# ------------------------------------------------------- simulated environment


def test_environment_rejects_unknown_actions_and_targets(isolated_db):
    env = sim.SimulatedEnvironment()

    with pytest.raises(sim.UnknownSimulatedActionError):
        env.run("rm -rf /", "payment-api")
    with pytest.raises(sim.SimulatedActionError, match="not a simulated component"):
        env.run("restart_payment_service", "prod-payment-cluster")
    with pytest.raises(sim.SimulatedActionError):
        env.health_check("10.0.0.1")


def test_environment_tracks_simulated_state(isolated_db):
    env = sim.SimulatedEnvironment()

    assert env.health_check("payment-api") == {
        "component": "payment-api", "healthy": False, "status": "unknown",
        "simulated": True,
    }
    first = env.run("restart_payment_service", "payment-api")
    env.run("restart_payment_service", "payment-api")

    assert first["state_before"] == "unknown"
    assert first["state_after"] == "healthy"
    state = env.get_component("payment-api")
    assert state.restart_count == 2
    assert state.last_action == "restart_payment_service"


def test_configured_failure_degrades_component(isolated_db):
    env = sim.SimulatedEnvironment(failing_actions={"recover_dependency"})

    with pytest.raises(sim.SimulatedActionError, match="Simulated failure"):
        env.run("recover_dependency", "fraud-check")
    assert env.get_component("fraud-check").status == "degraded"


# ------------------------------------------------------------------- settings


def test_remediation_settings_defaults(monkeypatch):
    for name in ("IRC_REMEDIATION_APPROVAL_TTL_SECONDS", "IRC_SIMULATE_REMEDIATION_FAILURE",
                 "IRC_VERIFICATION_MAX_ERRORS"):
        monkeypatch.delenv(name, raising=False)

    assert get_remediation_settings() == RemediationSettings()


def test_remediation_settings_from_env(monkeypatch):
    monkeypatch.setenv("IRC_REMEDIATION_APPROVAL_TTL_SECONDS", "60")
    monkeypatch.setenv("IRC_REMEDIATION_COOLDOWN_SECONDS", "0")
    monkeypatch.setenv("IRC_VERIFICATION_MAX_ERRORS", "2")
    monkeypatch.setenv("IRC_SIMULATE_REMEDIATION_FAILURE", " recover_dependency , ")

    loaded = get_remediation_settings()

    assert loaded.approval_ttl_seconds == 60
    assert loaded.action_cooldown_seconds == 0
    assert loaded.verification_max_errors == 2
    assert loaded.simulated_failure_actions == ("recover_dependency",)


@pytest.mark.parametrize(
    "name,value",
    [("IRC_REMEDIATION_APPROVAL_TTL_SECONDS", "0"),
     ("IRC_VERIFICATION_MAX_ERRORS", "-1"),
     ("IRC_VERIFICATION_MIN_SUCCESSES", "abc")],
)
def test_invalid_remediation_settings(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError):
        get_remediation_settings()
