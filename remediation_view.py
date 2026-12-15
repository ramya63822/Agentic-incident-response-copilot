"""Streamlit panel for simulated, approval-gated remediation.

Rendered in the incident detail's Response tab.
Every state change goes through :mod:`incident_copilot.remediation_engine`,
which enforces the safety rules; this module only collects explicit
engineer input and displays results.
"""

from __future__ import annotations

import streamlit as st

from incident_copilot import remediation_engine as engine
from incident_copilot.incident_store import CLOSED_STATUSES
from incident_copilot.monitor import LogSourceError
from ui_theme import badge, bullets, escape, log_block, prose, timestamp

RISK_DISPLAY = {"Low": st.info, "Medium": st.warning, "High": st.error}
VERIFICATION_DISPLAY = {
    engine.RECOVERED: st.success,
    engine.NOT_RECOVERED: st.error,
    engine.PENDING: st.info,
    engine.INCONCLUSIVE: st.warning,
}
STATUS_LABELS = {
    engine.STATUS_APPROVED: "Approved - awaiting execution",
    engine.STATUS_REJECTED: "Rejected",
    engine.STATUS_CANCELLED: "Approval cancelled",
    engine.STATUS_EXPIRED: "Approval expired",
    engine.STATUS_EXECUTING: "Executing",
    engine.STATUS_EXECUTED: "Executed - verification pending",
    engine.STATUS_EXECUTION_FAILED: "Execution failed",
    engine.STATUS_VERIFIED: "Recovery verified",
    engine.STATUS_VERIFICATION_FAILED: "Service not recovered",
}
STATUS_TONES = {
    engine.STATUS_APPROVED: "blue",
    engine.STATUS_EXECUTING: "blue",
    engine.STATUS_EXECUTED: "orange",
    engine.STATUS_EXECUTION_FAILED: "red",
    engine.STATUS_VERIFIED: "green",
    engine.STATUS_VERIFICATION_FAILED: "red",
}
# Steps finished in each state; states not listed ended at the decision.
STEPS = ("Recommended", "Approved", "Executed (simulated)", "Recovery verified")
STEPS_DONE = {
    engine.STATUS_APPROVED: 2,
    engine.STATUS_EXECUTING: 2,
    engine.STATUS_EXECUTION_FAILED: 2,
    engine.STATUS_EXECUTED: 3,
    engine.STATUS_VERIFICATION_FAILED: 3,
    engine.STATUS_VERIFIED: 4,
}


def _steps(done: int) -> str:
    """Progress line: finished steps are ticked, the others are grey."""
    return " :gray[→] ".join(
        f":green[✓ {step}]" if number <= done else f":gray[{number} {step}]"
        for number, step in enumerate(STEPS, start=1)
    )


def _run(action, *args, **kwargs) -> None:
    """Call an engine function, rerun on success, show rule violations."""
    try:
        action(*args, **kwargs)
    except (ValueError, LookupError, LogSourceError) as error:
        st.error(str(error))
        return
    st.rerun()


def _render_recommendation(
    incident: dict, recommendation: dict, actor: str, report: dict | None,
    pending_actions: set[str], locked_reason: str | None = None,
) -> None:
    incident_id = incident["id"]
    action_id = recommendation["action_id"]

    with st.container(border=True):
        title_col, risk_col = st.columns([2.2, 1], vertical_alignment="center")
        title_col.markdown(
            f"**{recommendation['title']}** → `{recommendation['target']}`"
        )
        with risk_col:
            RISK_DISPLAY.get(recommendation["risk_level"], st.warning)(
                f"Risk: {recommendation['risk_level']}"
                + (
                    f" (raised from {recommendation['base_risk_level']})"
                    if recommendation["risk_level"] != recommendation["base_risk_level"]
                    else ""
                )
            )
        for reason in recommendation["risk_reasons"]:
            st.caption(f"Risk note: {reason}")
        st.write(f"**Action:** {recommendation['description']}")
        st.write(f"**Why:** {recommendation['reason']}")
        st.write(f"**Expected outcome:** {recommendation['expected_outcome']}")
        risks_col, checks_col = st.columns(2, gap="medium")
        risks_col.markdown(
            "**Risks:**\n" + "\n".join(f"- {risk}" for risk in recommendation["risks"])
        )
        checks_col.markdown(
            "**Check before approving:**\n"
            + "\n".join(f"- {item}" for item in recommendation["preconditions"])
        )
        st.caption(f"Rollback: {recommendation['rollback']}")
        if recommendation["evidence"]:
            st.markdown("**Supporting log evidence**")
            log_block(recommendation["evidence"])

        if incident["status"] in CLOSED_STATUSES:
            st.caption("Incident is closed; remediation is disabled.")
            return
        if locked_reason:
            st.caption(locked_reason)
            return
        if not actor:
            st.caption("Enter your name in the sidebar to approve or reject.")
            return
        if action_id in pending_actions:
            st.caption("This action is already approved; execute or cancel it below.")
            return

        with st.form(f"remediation_form_{incident_id}_{action_id}"):
            confirmed = st.checkbox(
                "I have reviewed the evidence, risks and expected outcome, and "
                "approve running this simulated action.",
                key=f"remediation_confirm_{incident_id}_{action_id}",
            )
            note = st.text_input(
                "Justification (required for High risk) / rejection reason",
                key=f"remediation_note_{incident_id}_{action_id}",
            )
            approve_col, reject_col = st.columns(2)
            approve = approve_col.form_submit_button("Approve", type="primary")
            reject = reject_col.form_submit_button("Reject")

        if approve:
            _run(
                engine.approve_remediation, incident_id, action_id, actor,
                confirm=confirmed, justification=note, report=report,
            )
        elif reject:
            _run(
                engine.reject_remediation, incident_id, action_id, actor,
                reason=note, report=report,
            )


def _render_verification(verification: dict) -> None:
    details = verification["details"]
    VERIFICATION_DISPLAY.get(verification["status"], st.info)(
        f"{verification['checked_at'][:19]} by {verification['checked_by']}: "
        f"{details.get('summary', verification['status'])}"
    )
    for check in details.get("checks", []):
        mark = "✅" if check["passed"] else "❌"
        st.caption(f"{mark} {check['check']}: {check['detail']}")
    if details.get("error_lines"):
        log_block(details["error_lines"])


def _render_history_item(item: dict, actor: str, incident_open: bool) -> None:
    remediation_id = item["id"]
    recommendation = item["recommendation"]

    with st.container(border=True):
        st.markdown(
            f"**#{remediation_id} {recommendation.get('title', item['action_id'])}** "
            f"→ `{item['target'] or 'n/a'}` · risk {item['risk_level']} "
            + badge(STATUS_LABELS.get(item["status"], item["status"]),
                    STATUS_TONES.get(item["status"], "gray"))
        )
        if item["status"] in STEPS_DONE:
            st.markdown(_steps(STEPS_DONE[item["status"]]))
        decision = "Rejected" if item["status"] == engine.STATUS_REJECTED else "Approved"
        st.caption(
            f"{decision} by {escape(item['decided_by'])} at {timestamp(item['decided_at'])}"
            + (f" — {escape(item['decision_note'])}" if item["decision_note"] else "")
        )

        result = item.get("execution_result")
        if result:
            st.caption(
                f"Executed by {escape(item['executed_by'])} at {timestamp(item['executed_at'])} "
                "(simulated)"
            )
            if result.get("error"):
                st.error(f"Execution failed: {result['error']}")
            bullets(result.get("steps", []))

        for verification in item.get("verifications", []):
            _render_verification(verification)

        if not actor or not incident_open:
            return

        if item["status"] == engine.STATUS_APPROVED:
            col_exec, col_cancel = st.columns(2)
            if col_exec.button(
                "Execute simulated action",
                key=f"remediation_execute_{remediation_id}",
                type="primary",
            ):
                _run(engine.execute_remediation, remediation_id, actor)
            if col_cancel.button(
                "Cancel approval", key=f"remediation_cancel_{remediation_id}"
            ):
                _run(engine.cancel_remediation, remediation_id, actor)
        elif item["status"] in engine.VERIFIABLE_STATUSES:
            if st.button(
                "Verify recovery", key=f"remediation_verify_{remediation_id}"
            ):
                _run(engine.verify_remediation, remediation_id, actor)


def render_remediation_panel(
    incident: dict,
    actor: str,
    report: dict | None = None,
    locked_reason: str | None = None,
) -> None:
    """Show recommendations, approval controls and remediation history.

    With ``locked_reason`` (operator not signed in) every control is hidden
    and the reason is shown instead; the panel stays read-only.
    """
    if locked_reason:
        actor = ""
    st.markdown("### Remediation (simulated, approval required)")
    st.caption(
        "Actions come from a fixed allowlist and run only against simulated "
        "components. No commands are executed and no real infrastructure is "
        "contacted. AI output never selects an action."
    )

    st.markdown(
        "Each step needs its own click by a named engineer: "
        "review → approve → execute → verify."
    )

    plan = engine.recommend_remediations(incident, report)
    history = engine.list_remediations(incident["id"])
    pending_actions = {
        item["action_id"] for item in history
        if item["status"] == engine.STATUS_APPROVED
    }

    for note in plan["notes"]:
        st.caption(f"Note: {note}")

    if plan["recommendations"]:
        st.markdown("**Recommended actions**")
        for recommendation in plan["recommendations"]:
            _render_recommendation(
                incident, recommendation, actor, report, pending_actions,
                locked_reason,
            )
    else:
        st.info(f"No automated action recommended. {plan['no_action_reason']}")

    if plan["related_hypotheses"]:
        st.markdown("**Related AI hypotheses (context only, not confirmed)**")
        bullets(
            f"{prose(' '.join(str(hypothesis['hypothesis']).split()))} "
            f"(confidence {hypothesis['confidence']}, {hypothesis['grounding']})"
            for hypothesis in plan["related_hypotheses"]
        )

    if history:
        st.markdown("**Remediation history**")
        incident_open = incident["status"] not in CLOSED_STATUSES
        for item in history:
            _render_history_item(item, actor, incident_open)
