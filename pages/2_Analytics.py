"""Incident analytics dashboard.

Every value is computed by :mod:`incident_copilot.analytics` from the
persisted SQLite records at page load; nothing here is entered by hand.
Metrics whose inputs are missing are shown as N/A.
"""

from __future__ import annotations

from datetime import date

import altair as alt
import pandas as pd
import streamlit as st

from operator_auth_view import apply_streamlit_secrets, require_dashboard_access

apply_streamlit_secrets()  # before incident_copilot imports

from incident_copilot import analytics as an  # noqa: E402
from ui_theme import apply_theme, page_header, render_navigation  # noqa: E402

st.set_page_config(page_title="Analytics", page_icon="📈", layout="wide")
apply_theme()
require_dashboard_access()
render_navigation()
page_header(
    "Incident Analytics",
    "Computed from the incidents, timeline events and remediation records stored "
    "in SQLite. Incidents come from a simulated payment service; remediation is "
    "simulated."
)

# Categorical slots 1-2 and a one-hue sequential ramp (light -> dark) for the
# ordinal severity scale; text stays in the theme's ink colours.
SERIES_1, SERIES_2 = "#1F4FFF", "#D9622B"  # chartCategoricalColors in config.toml
SEVERITY_COLOURS = {"Low": "#B9C6FF", "Medium": "#7F97FF",
                    "High": "#1F4FFF", "Critical": "#12298A"}
COUNT_AXIS = alt.Axis(tickMinStep=1, format="d")  # incident counts are whole numbers

options = an.filter_options()
if options["first_date"] is None:
    st.info(
        "No incidents have been recorded yet. Start the payment API and traffic "
        "simulator, open the main dashboard so monitoring runs, then return here."
    )
    st.stop()

# ------------------------------------------------------------------ filters

with st.container(border=True, key="analytics_filters"):
    cols = st.columns([3.6, 2, 2, 2, 2, 1.1])
    date_range = cols[0].date_input(
        "Detected between (UTC)",
        value=(options["first_date"], options["last_date"]),
        min_value=options["first_date"],
        max_value=options["last_date"],
        key="analytics_dates",
    )
    categories = cols[1].multiselect("Category", options["categories"],
                                     key="analytics_categories", placeholder="All")
    severities = cols[2].multiselect("Severity", options["severities"],
                                     key="analytics_severities", placeholder="All")
    services = cols[3].multiselect("Service", options["services"],
                                   key="analytics_services", placeholder="All")
    statuses = cols[4].multiselect("Status", options["statuses"],
                                   key="analytics_statuses", placeholder="All")
    granularity_label = cols[5].radio("Trend by", ["Auto", "Day", "Week"],
                                      key="analytics_granularity")

dates = tuple(date_range) if isinstance(date_range, (tuple, list)) else (date_range,)
filters = an.AnalyticsFilters(
    start_date=dates[0] if dates else None,
    end_date=dates[1] if len(dates) > 1 else (dates[0] if dates else None),
    categories=tuple(categories),
    severities=tuple(severities),
    services=tuple(services),
    statuses=tuple(statuses),
)
granularity = None if granularity_label == "Auto" else granularity_label.lower()
data = an.compute_analytics(filters, granularity)
summary = data["summary"]

# ------------------------------------------------------------------ summary

st.subheader("Summary")
tiles = st.columns(5)
tiles[0].metric("Total incidents", summary["total"])
tiles[1].metric("Active", summary["active"],
                help="Open and not yet mitigated: Active, Acknowledged or Investigating.")
tiles[2].metric("Mitigated", summary["mitigated"])
tiles[3].metric("Resolved", summary["resolved"], help="Closed by an engineer.")
tiles[4].metric("Closed", summary["closed"],
                help=f"Resolved ({summary['resolved']}) + auto-recovered "
                     f"({summary['recovered']}).")

if summary["total"] == 0:
    st.info("No incidents match these filters.")
    st.stop()

times = data["time_metrics"]
tiles = st.columns(4)
for col, key, label, help_text in (
    (tiles[0], "mttd", "MTTD", "Mean of created_at − first_seen (first logged error "
                               "to incident record). Includes monitor polling delay."),
    (tiles[1], "mtta", "MTTA", "Mean of acknowledged_at − created_at."),
    (tiles[2], "mttr", "MTTR", "Mean of resolved_at − created_at for Resolved incidents."),
    (tiles[3], "mean_time_to_auto_recovery", "Mean time to auto-recovery",
     "Mean of recovered_at − created_at for automatically Recovered incidents."),
):
    stats = times[key]
    col.metric(label, an.format_duration(stats["mean_seconds"]), help=help_text)
    excluded = stats["excluded_missing_or_unparseable"] + stats["excluded_negative"]
    col.caption(
        f"median {an.format_duration(stats['median_seconds'])} · n={stats['count']}"
        + (f" · {excluded} excluded" if excluded else "")
    )

# ------------------------------------------------------------------- trends

st.subheader("Incident trend")
trend = pd.DataFrame(data["trend"]["periods"])
if trend.empty:
    st.info("No detection dates available for the selected range.")
else:
    st.caption(f"Per {data['trend']['granularity']} (UTC). Detected = incident records "
               "created; closed = currently-closed incidents by resolution or "
               "recovery date, which can be later than the selected detection dates.")
    if data["trend"]["closed_not_plotted"]:
        st.caption(f"{data['trend']['closed_not_plotted']} closed incident(s) not plotted: "
                   "closing date missing, unreadable or before the period shown.")
    # The periods are UTC calendar dates. Both charts use preformatted text on an
    # ordered axis, not a time scale: a browser would convert dates to the
    # viewer's time zone (moving them to the previous day west of UTC) and label
    # short ranges with hours.
    dates_shown = [date.fromisoformat(period) for period in trend["period"]]
    trend["label"] = [f"{day.day} {day:%b %Y}" for day in dates_shown]
    period_axis = alt.X("label:O", title=None, sort=None,
                        scale=alt.Scale(domain=list(trend["label"])),
                        axis=alt.Axis(labelAngle=0, labelOverlap="greedy"))
    period_tooltip = alt.Tooltip(
        "label:N",
        title="Week starting" if data["trend"]["granularity"] == "week" else "Date")
    legend_above = {"orient": "top", "symbolType": "circle"}
    long = trend.melt(id_vars="label", value_vars=["detected", "closed"],
                      var_name="series", value_name="incidents")
    line = (
        alt.Chart(long)
        .mark_line(point=alt.OverlayMarkDef(size=64), strokeWidth=2)
        .encode(
            x=period_axis,
            y=alt.Y("incidents:Q", title="Incidents", axis=COUNT_AXIS),
            color=alt.Color("series:N", title=None, legend=alt.Legend(**legend_above),
                            scale=alt.Scale(domain=["detected", "closed"],
                                            range=[SERIES_1, SERIES_2])),
            tooltip=[period_tooltip,
                     alt.Tooltip("series:N", title="Series"),
                     alt.Tooltip("incidents:Q", title="Incidents")],
        )
        .properties(height=260)
    )
    st.altair_chart(line, width="stretch")

    severity_long = trend.melt(id_vars="label", value_vars=list(an.SEVERITIES),
                               var_name="severity", value_name="incidents")
    severity_long = severity_long[severity_long["incidents"] > 0]
    if not severity_long.empty:
        stacked = (
            alt.Chart(severity_long)
            # 70% of the space per period, capped so short ranges stay readable.
            .mark_bar(width=alt.ExprRef("min(64, 0.7 * bandwidth('x'))"),
                      stroke="#FAFAF8", strokeWidth=1)
            .encode(
                x=period_axis,
                y=alt.Y("incidents:Q", title="Detected incidents", axis=COUNT_AXIS),
                color=alt.Color("severity:N", title="Severity",
                                legend=alt.Legend(**legend_above),
                                scale=alt.Scale(domain=list(SEVERITY_COLOURS),
                                                range=list(SEVERITY_COLOURS.values())),
                                sort=list(SEVERITY_COLOURS)),
                order=alt.Order("severity_rank:Q"),
                tooltip=[period_tooltip,
                         alt.Tooltip("severity:N", title="Severity"),
                         alt.Tooltip("incidents:Q", title="Incidents")],
            )
            .transform_calculate(
                severity_rank="indexof(['Low','Medium','High','Critical'], datum.severity)"
            )
            .properties(height=220)
        )
        st.altair_chart(stacked, width="stretch")
    with st.expander("Trend table"):
        st.dataframe(trend.drop(columns="label"), hide_index=True)


def bar_chart(rows: list[dict], label: str, value: str, title: str,
              colour: str | dict = SERIES_1) -> None:
    """Horizontal bar chart sorted by value, with tooltips."""
    frame = pd.DataFrame(rows)
    encoding = {
        "x": alt.X(f"{value}:Q", title=title, axis=COUNT_AXIS),
        "y": alt.Y(f"{label}:N", title=None, sort="-x", axis=alt.Axis(labelLimit=220)),
        "tooltip": [alt.Tooltip(f"{label}:N"), alt.Tooltip(f"{value}:Q", title=title)],
    }
    mark = {"cornerRadiusTopRight": 4, "cornerRadiusBottomRight": 4, "size": 22}
    if isinstance(colour, dict):
        encoding["color"] = alt.Color(f"{label}:N", legend=None,
                                      scale=alt.Scale(domain=list(colour),
                                                      range=list(colour.values())))
        chart = alt.Chart(frame).mark_bar(**mark)
    else:
        chart = alt.Chart(frame).mark_bar(color=colour, **mark)
    st.altair_chart(
        # 36px per bar plus room for the axis and its title.
        chart.encode(**encoding).properties(height=50 + 36 * len(frame)),
        width="stretch",
    )


# ------------------------------------------------------------- distribution

st.subheader("Distribution")
distribution = data["distribution"]
left, right = st.columns(2)
with left:
    st.markdown("**By technical category**")
    bar_chart([{"category": k, "incidents": v} for k, v in distribution["by_category"].items()],
              "category", "incidents", "Incidents")
with right:
    st.markdown("**By severity**")
    bar_chart([{"severity": k, "incidents": v} for k, v in distribution["by_severity"].items()],
              "severity", "incidents", "Incidents",
              {s: SEVERITY_COLOURS.get(s, SERIES_1) for s in distribution["by_severity"]})
st.markdown("**Category × severity**")
st.dataframe(distribution["category_by_severity"], hide_index=True)

st.subheader("Most affected services")
services_rows = data["top_services"]
bar_chart(services_rows, "service", "incidents", "Incidents")
st.dataframe(services_rows, hide_index=True)

# ------------------------------------------------- recurrence & correlation

st.subheader("Recurrence and correlation")
recurrence = data["recurrence"]
tiles = st.columns(4)
tiles[0].metric("Repeat detections", recurrence["repeat_detections"],
                help="Detection cycles merged into an already-open incident.")
tiles[1].metric("Recurring fingerprints", len(recurrence["recurring_fingerprints"]),
                help="service|category combinations with 2+ incident records.")
tiles[2].metric("Reopened incidents", recurrence["reopened_incidents"])
tiles[3].metric("Correlated groups", len(recurrence["correlation_groups"]),
                help="Correlation ids shared by 2+ incidents (same service, close in time).")
if recurrence["recurring_fingerprints"]:
    st.markdown("**Recurring fingerprints**")
    st.dataframe(recurrence["recurring_fingerprints"], hide_index=True)
if recurrence["correlation_groups"]:
    st.markdown("**Correlated incident groups**")
    st.dataframe(recurrence["correlation_groups"], hide_index=True)
if recurrence["category_pairs"]:
    st.markdown("**Categories that occur together in correlated groups**")
    st.dataframe(recurrence["category_pairs"], hide_index=True)
if not (recurrence["recurring_fingerprints"] or recurrence["correlation_groups"]):
    st.caption("No recurring fingerprints or multi-incident correlation groups "
               "in the selected incidents.")

# --------------------------------------------------------------- remediation

st.subheader("Remediation (simulated)")
remediation = data["remediation"]
if not remediation["available"]:
    st.info(remediation["reason"])
elif remediation["records"] == 0:
    st.info("No remediation has been approved or rejected for the selected incidents.")
else:
    tiles = st.columns(4)
    tiles[0].metric("Approval rate", an.format_rate(remediation["approval_rate"]),
                    help="Approved / (approved + rejected) decisions.")
    tiles[1].metric("Execution rate", an.format_rate(remediation["execution_rate"]),
                    help="Executed / approved.")
    tiles[2].metric("Execution success", an.format_rate(remediation["execution_success_rate"]),
                    help="Executions that did not fail / executed.")
    tiles[3].metric("Verification success",
                    an.format_rate(remediation["verification_success_rate"]),
                    help="Verified / (verified + not recovered). Pending and "
                         "inconclusive checks are excluded.")
    st.caption(
        f"{remediation['records']} decisions: {remediation['approved']} approved, "
        f"{remediation['rejected']} rejected, {remediation['cancelled']} cancelled, "
        f"{remediation['expired']} expired, {remediation['awaiting_execution']} awaiting "
        f"execution, {remediation['awaiting_verification']} awaiting verification. "
        "Mean approval → execution: "
        f"{an.format_duration(remediation['mean_seconds_approval_to_execution'])}."
    )
    st.dataframe(remediation["by_action"], hide_index=True)
    if remediation["verification_attempts"]:
        st.caption("Verification attempts: " + ", ".join(
            f"{status} {n}" for status, n in remediation["verification_attempts"].items()))

# ------------------------------------------------------- quality & definitions

quality = data["data_quality"]
issues = {k: v for k, v in quality.items()
          if k not in ("incidents", "incidents_in_database") and v}
st.caption(
    f"Showing {quality['incidents']} of {quality['incidents_in_database']} stored incidents."
    + (" Data gaps: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in issues.items())
       if issues else "")
)
with st.expander("Metric definitions"):
    st.markdown(an.__doc__.split("Metric definitions\n------------------\n", 1)[1])
