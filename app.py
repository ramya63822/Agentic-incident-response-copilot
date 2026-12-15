"""Incident workspace: monitoring, incident list and the selected incident.

Monitoring runs here on every rerun. Presentation helpers live in
``ui_theme``; the report and remediation panels have their own modules.
"""

import streamlit as st
from datetime import datetime

# Before any incident_copilot import: some modules read paths at import time.
from operator_auth_view import apply_streamlit_secrets

apply_streamlit_secrets()

from incident_copilot.log_parser import analyze_log_text
from incident_copilot.sample_data import load_sample_log

from incident_copilot.config import get_detection_settings

from incident_copilot.monitor import (
    LogSourceError,
    check_for_incident_signals,
    load_payment_api_logs,
    payment_log_source,
)

from incident_copilot.incident_classifier import classify_incident
from incident_copilot.incident_store import (
    ALL_STATUSES,
    ALLOWED_TRANSITIONS,
    CLOSED_STATUSES,
    STATUS_RESOLVED,
    IncidentNotFoundError,
    add_incident_note,
    assign_incident,
    change_status,
    get_incident,
    list_correlated_incidents,
    list_incident_events,
    record_incident,
    list_incidents,
    recover_stale_incidents,
)

from incident_copilot.investigation_engine import (
    investigate_incident,
)
from incident_copilot import vector_store

from operator_auth_view import (
    SIGN_IN_REQUIRED_MESSAGE,
    render_operator_sign_in,
    require_dashboard_access,
)

from report_view import (
    render_evidence_explorer,
    render_investigation_report,
    render_technical_classification,
)
from remediation_view import render_remediation_panel
from ui_theme import (
    apply_theme,
    badge,
    bullets,
    escape,
    field_grid,
    log_block,
    mono,
    page_header,
    prose,
    render_navigation,
    severity_badge,
    status_badge,
    timestamp,
)

SELECTED_KEY = "selected_incident_id"
ABOUT = """
- **Monitoring:** Detect recurring errors in simulated service logs.
- **Incident persistence:** Store incidents and their history in SQLite.
- **Log analysis:** Identify and summarize error signals.
- **Evidence retrieval:** Search operational runbooks and historical incidents.
- **AI investigation:** Compare possible causes against retrieved evidence.
- **Report generation:** Present findings, uncertainty, and next steps.
- **Agent orchestration:** Coordinate investigation steps using LangGraph.
- **Simulated remediation:** Engineer-approved, allowlisted actions on
  simulated components, with log-based recovery verification.
- **Evaluation:** Test the system against incidents with known causes.
"""


# ==================================================
# 1. PAGE CONFIGURATION
# ==================================================

st.set_page_config(
    page_title="Agentic Incident Response Copilot",
    page_icon="🔎",
    layout="wide",
)
apply_theme()

# Private dashboards stop here until a viewer or operator signs in.
require_dashboard_access()

render_navigation()
page_header(
    "Agentic Incident Response Copilot",
    "Detects recurring errors, retrieves operational evidence and investigates "
    "possible root causes with an LLM. Engineers approve every action.",
)

engineer_name = st.sidebar.text_input(
    "Engineer name",
    value=st.session_state.get("engineer_name", ""),
    help="Recorded in the incident timeline for every human action.",
)
st.session_state["engineer_name"] = engineer_name.strip()

# Controls that change state are only enabled for a signed-in operator
# (or when sign-in is off for local development).
operator_authorized = render_operator_sign_in()
actor = st.session_state["engineer_name"] if operator_authorized else ""

status_filter = st.sidebar.multiselect(
    "Show incident statuses",
    options=list(ALL_STATUSES),
    default=list(ALL_STATUSES),
)

with st.sidebar.expander("About this project", key="about_project"):
    st.markdown(ABOUT)


@st.cache_resource(show_spinner="Preparing the knowledge base (first start)...")
def prepare_knowledge_base() -> tuple[int, str | None]:
    """Index the knowledge files once if the vector store is empty."""
    try:
        return vector_store.ensure_knowledge_base(), None
    except Exception as error:  # noqa: BLE001 - retrieval failures are non-fatal
        return 0, str(error)


# ==================================================
# 2. AUTOMATIC INCIDENT MONITORING
# ==================================================

def select_incident(incident_id: int) -> None:
    """Open an incident in the detail panel (used as a button callback)."""
    st.session_state[SELECTED_KEY] = incident_id


def render_detection(result: dict, saved: dict) -> None:
    """Alert for a detection, with its full evidence one click away."""
    st.error(
        f"**Incident detected!** {escape(result['title'])} · "
        f"{result['error_count']} errors in {result['window_seconds']} s · "
        f"severity {escape(result['severity'])}"
    )
    with st.container(horizontal=True, vertical_alignment="center"):
        st.button(
            f"Open incident #{saved['id']}",
            key="open_detected_incident",
            on_click=select_incident,
            args=(saved["id"],),
        )
        st.caption(
            "The detector found an error pattern. "
            "This is not a confirmed root cause."
        )

    with st.expander("Detection details", key="detection_details"):
        field_grid([
            ("Service", mono(result["service"])),
            ("Errors detected", mono(result["error_count"])),
            ("Detection window", mono(f"{result['window_seconds']} sec")),
            ("Incident", f"{mono('#' + str(saved['id']))} {status_badge(saved['status'])}"),
            ("First seen (UTC)", timestamp(result["first_seen"])),
            ("Latest error event (UTC)", timestamp(result["last_seen"])),
        ])
        st.write(prose(result["description"]))

        st.markdown("**Detection signals fired**")
        bullets(
            f"`{signal['signal']}` — {prose(signal['description'])}"
            for signal in result["signals"]
        )

        render_technical_classification(result["technical_classification"])

        st.markdown("**Evidence collected**")
        log_block(result["evidence"])


def run_monitoring() -> None:
    """Read the logs, record or recover incidents, and show the outcome."""
    detection_settings = get_detection_settings()

    with st.container(horizontal=True, vertical_alignment="center",
                      key="monitoring_strip"):
        st.markdown(
            f":gray[Log source] {mono(payment_log_source())}"
            f" &nbsp; :gray[Checked] "
            f"{mono(datetime.now().astimezone().strftime('%H:%M:%S'))}",
            width="stretch",
        )
        # Any click reruns the page, and monitoring runs on every rerun.
        st.button(
            "Check logs now", key="check_logs_now", icon=":material/refresh:",
            help="Runs detection again without losing your sign-in or reports.",
        )
        with st.popover("Detection rules"):
            st.markdown(
                "Monitoring uses the latest Payment API logs whenever the "
                "dashboard runs.\n\n"
                f"- **Error burst:** ≥{detection_settings.error_threshold} errors / "
                f"{detection_settings.error_window_seconds}s\n"
                f"- **Latency breach:** ≥{detection_settings.latency_breach_count} "
                f"requests ≥ {detection_settings.latency_threshold_ms:g} ms\n"
                f"- **Error rate:** ≥{detection_settings.error_rate_threshold:.0%} "
                f"of at least {detection_settings.error_rate_min_requests} requests\n\n"
                "Thresholds are configured with `IRC_*` environment variables."
            )

    try:
        log_text = load_payment_api_logs()
    except LogSourceError as error:
        # Do not treat an unreachable log source as "no errors": skip detection
        # and stale-incident recovery until the logs can be read again.
        st.error(
            "Could not read Payment API logs; monitoring is paused. "
            f"{error}"
        )
        return

    if not log_text.strip():
        st.info(
            "Waiting for Payment API logs. "
            "Start the API and traffic simulator to generate test events."
        )
        return

    monitor_result = check_for_incident_signals(
        log_text=log_text,
        settings=detection_settings,
        lookback_seconds=detection_settings.lookback_seconds,
    )

    if monitor_result:
        # Save or update the active incident.
        saved_incident = record_incident(
            monitor_result,
            max_evidence_lines=detection_settings.max_evidence_lines,
            correlation_window_seconds=(
                detection_settings.correlation_window_seconds
            ),
        )
        if saved_incident["status"] in CLOSED_STATUSES:
            # Same errors an engineer has already closed; nothing new recorded.
            st.info(
                f"No new errors since incident #{saved_incident['id']} was "
                f"closed ({saved_incident['status']}); the recent log window "
                "only contains errors already recorded there."
            )
        else:
            render_detection(monitor_result, saved_incident)
        return

    recovered_count = recover_stale_incidents(
        recovery_after_seconds=detection_settings.recovery_after_seconds
    )
    if recovered_count:
        st.success(f"{recovered_count} incident(s) marked as recovered.")
    else:
        st.info("No incident detected in the recent log window.")


# ==================================================
# 3. INCIDENT LIST
# ==================================================

def resolve_selection(incidents: list[dict]) -> dict:
    """The incident to show, kept stable across reruns.

    The choice lives in the session and in the page address (so a browser
    refresh keeps it). It never jumps when a newer incident arrives or when a
    status change moves the selected one outside the filter.
    """
    candidates = [st.session_state.get(SELECTED_KEY)]
    from_address = st.query_params.get("incident", "")
    if from_address.isascii() and from_address.isdigit() and len(from_address) < 12:
        candidates.append(int(from_address))

    selected = None
    for incident_id in candidates:
        if incident_id is None:
            continue
        try:
            selected = get_incident(incident_id)
            break
        except IncidentNotFoundError:
            continue
    selected = selected or incidents[0]

    st.session_state[SELECTED_KEY] = selected["id"]
    if from_address != str(selected["id"]):
        st.query_params["incident"] = str(selected["id"])
    return selected


def render_incident_list(incidents: list[dict], selected_id: int) -> None:
    st.caption(f"Showing {len(incidents)} most recent saved incidents.")
    with st.container(key="incident_list", gap="xsmall"):
        for item in incidents:
            st.button(
                f"{mono('#' + str(item['id']))} **{escape(item['title'])}**  \n"
                f"{severity_badge(item['severity'])} {status_badge(item['status'])}  \n"
                f":gray[{mono(item.get('technical_category', 'unknown'))} "
                f"{mono(str(item['last_seen'])[:16].replace('T', ' '))}]",
                key=f"select_incident_{item['id']}",
                type="primary" if item["id"] == selected_id else "secondary",
                on_click=select_incident,
                args=(item["id"],),
                width="stretch",
            )


# ==================================================
# 4. INCIDENT DETAIL
# ==================================================

def render_incident_header(saved: dict) -> None:
    provenance = classify_incident(saved["evidence"])["classification"]
    st.markdown(f"### {mono('#' + str(saved['id']))} {escape(saved['title'])}")
    st.markdown(" ".join([
        status_badge(saved["status"]),
        badge(f"{saved['severity']} severity",
              "red" if saved["severity"] == "Critical" else
              "orange" if saved["severity"] == "High" else "gray"),
        badge(str(saved.get("technical_category", "unknown")).replace("_", " ")),
        badge(f"Provenance: {provenance.replace('_', ' ')}"),
        badge(f"Assigned to {saved['assigned_to']}"
              if saved.get("assigned_to") else "Unassigned"),
    ]))


def render_overview(saved: dict) -> None:
    st.markdown("### Incident Details")
    fields = [
        ("Service", mono(saved["service"])),
        ("Errors detected", mono(saved["error_count"])),
        ("Technical category (rule-based)",
         mono(saved.get("technical_category", "unknown"))),
        ("First seen (UTC)", timestamp(saved["first_seen"])),
        ("Latest error (UTC)", timestamp(saved["last_seen"])),
        ("Record created (UTC)", timestamp(saved["created_at"])),
        ("Detection cycles with new evidence",
         mono(saved.get("occurrence_count", 1))),
    ]
    if saved.get("signals"):
        fields.append(("Detection signals", " ".join(
            mono(signal.get("signal")) for signal in saved["signals"])))
    if saved.get("acknowledged_at"):
        fields.append(("Acknowledged", f"{timestamp(saved['acknowledged_at'])} by "
                       f"{escape(saved.get('acknowledged_by'))}"))
    if saved.get("recovered_at"):
        fields.append(("Recovered at (UTC)", timestamp(saved["recovered_at"])))
    correlation_id = saved.get("correlation_id")
    if correlation_id:
        fields.append(("Correlation group", mono(correlation_id)))
    field_grid(fields)

    if saved.get("resolved_at"):
        st.write(
            f"**Resolved:** {timestamp(saved['resolved_at'])} by "
            f"{escape(saved.get('resolved_by'))} — "
            f"{escape(saved.get('resolution_summary'))}"
        )

    related = [
        item for item in list_correlated_incidents(correlation_id)
        if item["id"] != saved["id"]
    ] if correlation_id else []
    if related:
        st.caption(
            "Correlated incidents (same service, nearby in time): "
            + ", ".join(
                f"#{item['id']} {item['technical_category']} ({item['status']})"
                for item in related
            )
        )

    st.markdown("### Stored Evidence")
    if saved["evidence"]:
        log_block(saved["evidence"])
    else:
        st.info("No evidence is stored for this incident.")

    render_engineer_actions(saved)


def render_engineer_actions(saved: dict) -> None:
    incident_id = saved["id"]
    st.markdown("### Incident Response (engineer actions)")

    if not operator_authorized:
        st.info(SIGN_IN_REQUIRED_MESSAGE)
        return
    if not actor:
        st.info(
            "Enter your name in the sidebar to acknowledge, "
            "assign, annotate, or resolve incidents."
        )
        return

    with st.form(f"status_form_{incident_id}"):
        new_status = st.selectbox(
            "Change status",
            options=list(ALLOWED_TRANSITIONS.get(saved["status"], ())),
            key=f"new_status_{incident_id}",
        )
        resolution = st.text_input(
            "Resolution summary (required to resolve)",
            key=f"resolution_{incident_id}",
        )
        status_note = st.text_input(
            "Note (optional)",
            key=f"status_note_{incident_id}",
        )
        if st.form_submit_button("Update status"):
            try:
                change_status(
                    incident_id,
                    new_status,
                    actor,
                    note=status_note,
                    resolution_summary=(
                        resolution if new_status == STATUS_RESOLVED else None
                    ),
                )
                st.rerun()
            except ValueError as error:
                st.error(str(error))

    col_note, col_assign = st.columns(2)

    with col_note.form(f"note_form_{incident_id}"):
        note_text = st.text_area(
            "Add note", key=f"note_{incident_id}", height=80
        )
        if st.form_submit_button("Add note"):
            try:
                add_incident_note(incident_id, actor, note_text)
                st.rerun()
            except ValueError as error:
                st.error(str(error))

    with col_assign.form(f"assign_form_{incident_id}"):
        assignee = st.text_input(
            "Assign to",
            value=saved.get("assigned_to") or actor,
            key=f"assignee_{incident_id}",
        )
        if st.form_submit_button("Assign"):
            try:
                assign_incident(incident_id, assignee, actor)
                st.rerun()
            except ValueError as error:
                st.error(str(error))


def render_investigation(saved: dict) -> dict | None:
    """Investigation controls and report; returns the report if there is one."""
    incident_id = saved["id"]
    reports = st.session_state["investigation_reports"]

    st.markdown("### AI Incident Investigation")
    st.caption(
        "Retrieves runbooks and past incidents, asks the LLM for hypotheses, "
        "then checks every citation against the evidence."
        + ("" if operator_authorized
           else " Sign in as an operator to run an AI investigation.")
    )

    if st.button(
        "Investigate with AI",
        key=f"investigate_{incident_id}",
        type="primary",
        disabled=not operator_authorized,
    ):
        try:
            with st.spinner(
                "AI is retrieving evidence and investigating "
                "the incident. Please wait..."
            ):
                report = investigate_incident(saved, allow_fallback=True)
                reports[incident_id] = report

            if report.get("llm", {}).get("status") == "unavailable":
                st.warning(
                    "AI investigation unavailable; showing "
                    "deterministic findings only."
                )
            else:
                st.success("AI investigation completed successfully!")
        except Exception as error:
            st.error(f"Investigation failed: {error}")

    report = reports.get(incident_id)
    if report:
        render_investigation_report(report)
    else:
        st.info("No investigation has been run for this incident in this session.")
    return report


def render_timeline(saved: dict) -> None:
    st.markdown("### Timeline")
    st.caption("Every automatic and human change, oldest first (UTC).")
    bullets(
        f"{timestamp(event['created_at'])} "
        f"**{escape(event['event_type'])}** by {escape(event['actor'])}: "
        f"{escape(event['message'])}"
        for event in list_incident_events(saved["id"])
    )


def render_incident_detail(saved: dict) -> None:
    with st.container(border=True, key="incident_detail"):
        render_incident_header(saved)
        # One key for all incidents: the open tab stays open when another
        # incident is selected, its status changes or an alert appears above.
        overview, investigation, evidence, response, timeline = st.tabs(
            ["Overview", "Investigation", "Evidence", "Response", "Timeline"],
            key="incident_detail_tabs",
        )
        with overview:
            render_overview(saved)
        with investigation:
            report = render_investigation(saved)
        with evidence:
            if report:
                render_evidence_explorer(report, key=str(saved["id"]))
            else:
                st.info(
                    "Run an AI investigation to see which log lines, runbooks "
                    "and past incidents support each claim."
                )
        with response:
            render_remediation_panel(
                saved,
                actor,
                report,
                locked_reason=(
                    None if operator_authorized else SIGN_IN_REQUIRED_MESSAGE
                ),
            )
        with timeline:
            render_timeline(saved)


# ==================================================
# 5. WORKSPACE
# ==================================================

# Containers with fixed keys: their content can grow or shrink without moving
# (and so resetting) what is below them.
with st.container(key="monitoring", gap="small"):
    if vector_store.auto_init_enabled():
        indexed_chunks, knowledge_base_error = prepare_knowledge_base()
        if knowledge_base_error:
            st.warning(
                "Knowledge base could not be prepared; investigations will run "
                f"without retrieved evidence. ({knowledge_base_error})"
            )
        elif indexed_chunks:
            st.caption(f"Knowledge base initialised with {indexed_chunks} chunks.")
    run_monitoring()

# Preserve reports during Streamlit reruns.
if "investigation_reports" not in st.session_state:
    st.session_state["investigation_reports"] = {}

recent_incidents = list_incidents(limit=50)
incidents = [
    incident
    for incident in recent_incidents
    if incident["status"] in status_filter
]

with st.container(key="workspace"):
    st.subheader("Incident History")

    if incidents:
        closed_count = sum(
            1 for incident in incidents if incident["status"] in CLOSED_STATUSES
        )
        col1, col2, col3 = st.columns(3)
        col1.metric("Saved incidents", len(incidents))
        col2.metric("Open incidents", len(incidents) - closed_count)
        col3.metric("Resolved / recovered", closed_count)

        selected_incident = resolve_selection(incidents)
        with st.container(key="incident_columns"):
            list_column, detail_column = st.columns([1, 2.5], gap="medium")
        with list_column:
            render_incident_list(incidents, selected_incident["id"])
        with detail_column:
            if selected_incident["status"] not in status_filter:
                st.caption(
                    "The selected incident is outside the current status filter."
                )
            render_incident_detail(selected_incident)

    elif recent_incidents:
        st.info(
            "No saved incidents match the selected statuses. "
            "Adjust **Show incident statuses** in the sidebar."
        )

    else:
        st.info(
            "No incidents have been saved yet. "
            "Start the API and traffic simulator to generate test events."
        )


# ==================================================
# 6. TOOLS: MANUAL INTAKE AND LOG ANALYSIS
# ==================================================

st.subheader("Tools")
st.caption(
    "Try the rule-based log analysis on your own text. Nothing entered here "
    "is saved to the incident history."
)

with st.expander("Manual Incident Intake", key="manual_intake"):
    with st.form("incident_form", border=False):

        title = st.text_input(
            "Incident title",
            value="Payment service returning HTTP 500 errors",
        )

        severity = st.selectbox(
            "Severity",
            ["Low", "Medium", "High", "Critical"],
            index=2,
        )

        description = st.text_area(
            "What happened?",
            value=(
                "Payment requests started failing after "
                "the latest deployment."
            ),
            height=120,
        )

        submitted = st.form_submit_button(
            "Create incident",
            type="primary",
        )

    if submitted:
        if not title.strip() or not description.strip():
            st.error(
                "Please provide both an incident title and description."
            )
        else:
            st.session_state["incident"] = {
                "title": title.strip(),
                "severity": severity,
                "description": description.strip(),
            }
            st.success("Incident captured for initial investigation.")

incident = st.session_state.get("incident")

if incident:
    with st.container(border=True, key="manual_incident"):
        st.markdown("### Incident Summary")
        st.markdown(
            f"**Title:** {escape(incident['title'])} "
            f"{severity_badge(incident['severity'])}"
        )
        st.markdown(f"**Description:** {escape(incident['description'])}")

        st.markdown("### Initial Log Analysis")
        st.write(
            "Transparent rules identify common error signals. "
            "This analysis does not confirm the incident's root cause."
        )

        manual_log_text = st.text_area(
            "Log text",
            value=load_sample_log(),
            height=220,
            key="incident_log_text",
            help="Use sample logs or paste non-sensitive test logs.",
        )

        if st.button("Analyze logs"):
            result = analyze_log_text(manual_log_text)

            col1, col2, col3 = st.columns(3)
            col1.metric("Total lines", result["total_lines"])
            col2.metric("Error-like lines", result["error_count"])
            col3.metric("Warning-like lines", result["warning_count"])

            if result["signals"]:
                st.markdown("**Detected signals**")
                bullets(result["signals"])
            else:
                st.info("No error or warning keywords were detected.")

            if result["matching_lines"]:
                st.markdown("**Matching log lines**")
                log_block(result["matching_lines"])

            st.caption(
                "Rule-based output is a starting point, not a confirmed diagnosis."
            )
