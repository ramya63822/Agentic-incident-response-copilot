"""Incident analytics computed from persisted SQLite records.

Every number comes from the ``incidents``, ``incident_events``,
``remediation_actions`` and ``remediation_verifications`` tables at query
time; nothing is estimated or hard-coded. Metrics whose inputs are missing
are returned as ``None`` (shown as N/A) together with how many records were
excluded and why.

Metric definitions
------------------
All timestamps are parsed by SQLite (``julianday``), which normalises UTC
offsets. Unparseable values (for example legacy placeholders) are excluded
and counted, never guessed.

* **Status groups** - *Active*: open and not yet mitigated (``Active``,
  ``Acknowledged``, ``Investigating``); *Mitigated*: status ``Mitigated``;
  *Resolved*: status ``Resolved`` (closed by an engineer); *Closed*:
  ``Resolved`` + ``Recovered`` (auto-closed after errors stopped).
* **MTTD** (mean time to detect) - mean of ``created_at - first_seen``: from
  the first error line in the detection evidence to the incident record being
  created. It includes monitor polling delay (monitoring runs when the
  dashboard refreshes). It cannot see failures that started before the first
  logged error.
* **MTTA** (mean time to acknowledge) - mean of ``acknowledged_at -
  created_at`` for acknowledged incidents.
* **MTTR** (mean time to resolve) - mean of ``resolved_at - created_at`` for
  incidents currently ``Resolved``. Reopened-and-resolved-again incidents
  count from first detection to the latest resolution.
* **Mean time to auto-recovery** - mean of ``recovered_at - created_at`` for
  ``Recovered`` incidents (closed automatically, not by a human).
  Negative durations (clock skew or inconsistent records) are excluded and
  counted. Medians are reported next to means because a few long incidents
  dominate a mean.
* **Trend** - incidents detected per period by ``created_at`` and closed per
  period by ``resolved_at`` or ``recovered_at``. The two dates are independent:
  the series extends to the latest closing date of the selected incidents, even
  when that is after the last detection or the end of the date filter.
* **Recurrence** - *repeat detections*: detection cycles merged into an
  already-open incident (``occurrence_count - 1``); *recurring fingerprints*:
  a ``service|category`` fingerprint with two or more incident records (the
  problem came back after the earlier incident closed); *reopened*: incidents
  with a ``reopened`` timeline event.
* **Correlation patterns** - correlation groups (shared ``correlation_id``)
  containing two or more incidents, and how often category pairs occur
  together in such groups.
* **Remediation rates** - *approval rate*: approved / (approved + rejected)
  decisions; *execution rate*: executed / approved; *execution success
  rate*: executions that did not fail / executed; *verification success
  rate*: ``verified`` / (``verified`` + ``verification_failed``) - pending or
  inconclusive verifications are excluded and counted. All remediation is
  simulated (see ``remediation_engine``).

Filters (date range on ``created_at`` in UTC, category, severity, service,
status) restrict the incident set; remediation metrics follow the filtered
incidents.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

from incident_copilot.db import transaction
from incident_copilot.incident_store import (
    ALL_STATUSES,
    CLOSED_STATUSES,
    SEVERITY_RANK,
    STATUS_MITIGATED,
    STATUS_RECOVERED,
    STATUS_RESOLVED,
)

ACTIVE_STATUSES = ("Active", "Acknowledged", "Investigating")
SEVERITIES = tuple(sorted(SEVERITY_RANK, key=SEVERITY_RANK.get))
WEEKLY_THRESHOLD_DAYS = 90
MAX_TREND_PERIODS = 400
TOP_SERVICES_LIMIT = 10


@dataclass(frozen=True)
class AnalyticsFilters:
    """Incident filters; empty tuples / ``None`` mean "no filter"."""

    start_date: date | None = None
    end_date: date | None = None  # inclusive
    categories: tuple[str, ...] = ()
    severities: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    statuses: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")
        unknown = set(self.statuses) - set(ALL_STATUSES)
        if unknown:
            raise ValueError(f"Unknown status filter: {sorted(unknown)}")

    def where(self) -> tuple[str, list]:
        """SQL ``WHERE`` clause (without the keyword) and its parameters."""
        clauses: list[str] = []
        params: list = []
        if self.start_date:
            clauses.append("date(created_at) >= ?")
            params.append(self.start_date.isoformat())
        if self.end_date:
            clauses.append("date(created_at) <= ?")
            params.append(self.end_date.isoformat())
        for column, values in (
            ("technical_category", self.categories),
            ("severity", self.severities),
            ("service", self.services),
            ("status", self.statuses),
        ):
            if values:
                clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
                params.extend(values)
        return (" AND ".join(clauses) or "1 = 1"), params


def _filtered(filters: AnalyticsFilters) -> tuple[str, list]:
    """A ``WITH f AS (...)`` prefix selecting only the columns analytics need."""
    where, params = filters.where()
    return (
        "WITH f AS (SELECT id, service, severity, status, technical_category, "
        "first_seen, created_at, acknowledged_at, resolved_at, recovered_at, "
        "occurrence_count, fingerprint, correlation_id FROM incidents "
        f"WHERE {where}) "
    ), params


def _table_exists(connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


# --------------------------------------------------------------------------
# Sections
# --------------------------------------------------------------------------


def filter_options() -> dict:
    """Distinct values present in the data, for building filter widgets."""
    with transaction() as connection:
        def distinct(column: str) -> list[str]:
            return [
                row[0] for row in connection.execute(
                    f"SELECT DISTINCT {column} FROM incidents "
                    f"WHERE {column} IS NOT NULL ORDER BY {column}"
                )
            ]
        bounds = connection.execute(
            "SELECT MIN(date(created_at)), MAX(date(created_at)) FROM incidents"
        ).fetchone()
        return {
            "categories": distinct("technical_category"),
            "severities": sorted(distinct("severity"),
                                 key=lambda s: SEVERITY_RANK.get(s, 99)),
            "services": distinct("service"),
            "statuses": [s for s in ALL_STATUSES if s in distinct("status")],
            "first_date": date.fromisoformat(bounds[0]) if bounds[0] else None,
            "last_date": date.fromisoformat(bounds[1]) if bounds[1] else None,
        }


def status_summary(connection, filters: AnalyticsFilters) -> dict:
    prefix, params = _filtered(filters)
    counts = {
        row["status"]: row["n"]
        for row in connection.execute(
            prefix + "SELECT status, COUNT(*) AS n FROM f GROUP BY status", params
        )
    }
    total = sum(counts.values())
    return {
        "total": total,
        "active": sum(counts.get(s, 0) for s in ACTIVE_STATUSES),
        "mitigated": counts.get(STATUS_MITIGATED, 0),
        "resolved": counts.get(STATUS_RESOLVED, 0),
        "recovered": counts.get(STATUS_RECOVERED, 0),
        "closed": sum(counts.get(s, 0) for s in CLOSED_STATUSES),
        "by_status": {s: counts.get(s, 0) for s in ALL_STATUSES},
    }


def _period_expression(granularity: str, column: str) -> str:
    if granularity == "week":
        # Monday that starts the ISO week containing the timestamp.
        return f"date({column}, '-6 days', 'weekday 1')"
    return f"date({column})"


def _period_range(first: date, last: date, granularity: str) -> list[date]:
    step = timedelta(days=7 if granularity == "week" else 1)
    periods, current = [], first
    while current <= last and len(periods) < MAX_TREND_PERIODS:
        periods.append(current)
        current += step
    return periods


def incident_trend(connection, filters: AnalyticsFilters,
                   granularity: str | None = None) -> dict:
    """Incidents detected and closed per day or week, zero-filled.

    Detected uses ``created_at``; closed uses ``resolved_at`` or
    ``recovered_at`` of incidents that are currently closed. The date filter
    selects incidents by detection date, so the series runs on past its end
    when a selected incident closed later. ``closed_not_plotted`` counts closed
    incidents with no usable closing date, or one outside the series.
    """
    prefix, params = _filtered(filters)
    closed_statuses = ", ".join("?" for _ in CLOSED_STATUSES)
    detected_bounds = connection.execute(
        prefix + "SELECT MIN(date(created_at)), MAX(date(created_at)) FROM f", params
    ).fetchone()
    closed_bounds = connection.execute(
        prefix + "SELECT MIN(date(COALESCE(resolved_at, recovered_at))), "
        "MAX(date(COALESCE(resolved_at, recovered_at))), COUNT(*) FROM f "
        f"WHERE status IN ({closed_statuses})",
        [*params, *CLOSED_STATUSES],
    ).fetchone()
    closed_total = closed_bounds[2]
    if not (detected_bounds[0] or closed_bounds[0]):
        return {"granularity": granularity or "day", "periods": [],
                "closed_not_plotted": closed_total}
    first = filters.start_date or date.fromisoformat(detected_bounds[0] or closed_bounds[0])
    last = filters.end_date or date.fromisoformat(detected_bounds[1] or closed_bounds[1])
    if closed_bounds[1]:
        last = max(last, date.fromisoformat(closed_bounds[1]))
    if granularity is None:
        granularity = "week" if (last - first).days > WEEKLY_THRESHOLD_DAYS else "day"
    if granularity not in ("day", "week"):
        raise ValueError("granularity must be 'day' or 'week'")

    detected_period = _period_expression(granularity, "created_at")
    detected: dict[str, dict[str, int]] = {}
    for row in connection.execute(
        prefix + f"SELECT {detected_period} AS p, severity, COUNT(*) AS n "
        "FROM f WHERE p IS NOT NULL GROUP BY p, severity", params
    ):
        detected.setdefault(row["p"], {})[row["severity"]] = row["n"]

    closed_period = _period_expression(granularity, "COALESCE(resolved_at, recovered_at)")
    closed = {
        row["p"]: row["n"]
        for row in connection.execute(
            prefix + f"SELECT {closed_period} AS p, COUNT(*) AS n FROM f "
            f"WHERE status IN ({closed_statuses}) "
            "AND p IS NOT NULL GROUP BY p",
            [*params, *CLOSED_STATUSES],
        )
    }

    if granularity == "week":
        first -= timedelta(days=first.weekday())
    periods = []
    for period in _period_range(first, last, granularity):
        key = period.isoformat()
        by_severity = detected.get(key, {})
        periods.append({
            "period": key,
            "detected": sum(by_severity.values()),
            "closed": closed.get(key, 0),
            **{severity: by_severity.get(severity, 0) for severity in SEVERITIES},
        })
    plotted = sum(period["closed"] for period in periods)
    return {"granularity": granularity, "periods": periods,
            "closed_not_plotted": closed_total - plotted}


def distribution(connection, filters: AnalyticsFilters) -> dict:
    prefix, params = _filtered(filters)
    rows = connection.execute(
        prefix + "SELECT technical_category AS category, severity, COUNT(*) AS n "
        "FROM f GROUP BY technical_category, severity", params
    ).fetchall()
    by_category: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    matrix: dict[str, dict[str, int]] = {}
    for row in rows:
        category = row["category"] or "unknown"
        by_category[category] = by_category.get(category, 0) + row["n"]
        by_severity[row["severity"]] = by_severity.get(row["severity"], 0) + row["n"]
        matrix.setdefault(category, {})[row["severity"]] = row["n"]
    severities = sorted(by_severity, key=lambda s: SEVERITY_RANK.get(s, 99))
    return {
        "by_category": dict(sorted(by_category.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_severity": {s: by_severity[s] for s in severities},
        "category_by_severity": [
            {"category": c, **{s: matrix[c].get(s, 0) for s in severities}}
            for c in sorted(matrix, key=lambda c: (-by_category[c], c))
        ],
    }


def top_services(connection, filters: AnalyticsFilters,
                 limit: int = TOP_SERVICES_LIMIT) -> list[dict]:
    prefix, params = _filtered(filters)
    return [
        dict(row) for row in connection.execute(
            prefix + "SELECT service, COUNT(*) AS incidents, "
            "SUM(occurrence_count) AS detection_cycles, "
            f"SUM(status IN ({', '.join('?' for _ in CLOSED_STATUSES)})) AS closed, "
            "COUNT(DISTINCT technical_category) AS categories "
            "FROM f GROUP BY service ORDER BY incidents DESC, service LIMIT ?",
            [*params, *CLOSED_STATUSES, limit],
        )
    ]


def recurrence(connection, filters: AnalyticsFilters) -> dict:
    prefix, params = _filtered(filters)
    totals = connection.execute(
        prefix + "SELECT COUNT(*) AS incidents, "
        "COALESCE(SUM(MAX(occurrence_count, 1) - 1), 0) AS repeat_detections, "
        "SUM(occurrence_count > 1) AS incidents_with_repeats FROM f", params
    ).fetchone()
    fingerprints = [
        dict(row) for row in connection.execute(
            prefix + "SELECT fingerprint, service, technical_category AS category, "
            "COUNT(*) AS incidents, SUM(occurrence_count) AS detection_cycles, "
            "MIN(created_at) AS first_detected, MAX(created_at) AS last_detected "
            "FROM f WHERE fingerprint IS NOT NULL GROUP BY fingerprint "
            "HAVING COUNT(*) >= 2 ORDER BY incidents DESC, last_detected DESC", params
        )
    ]
    reopened = connection.execute(
        prefix + "SELECT COUNT(DISTINCT e.incident_id) FROM incident_events e "
        "JOIN f ON f.id = e.incident_id WHERE e.event_type = 'reopened'", params
    ).fetchone()[0]

    groups = [
        dict(row) for row in connection.execute(
            prefix + "SELECT correlation_id, COUNT(*) AS incidents, "
            "GROUP_CONCAT(DISTINCT service) AS services, "
            "GROUP_CONCAT(DISTINCT technical_category) AS categories, "
            "MIN(created_at) AS first_detected, MAX(created_at) AS last_detected "
            "FROM f WHERE correlation_id IS NOT NULL GROUP BY correlation_id "
            "HAVING COUNT(*) >= 2 ORDER BY incidents DESC, last_detected DESC", params
        )
    ]
    pairs: dict[tuple[str, str], int] = {}
    for group in groups:
        categories = sorted(set((group["categories"] or "").split(",")) - {""})
        for i, first in enumerate(categories):
            for second in categories[i + 1:]:
                pairs[(first, second)] = pairs.get((first, second), 0) + 1
    return {
        "incidents": totals["incidents"],
        "repeat_detections": totals["repeat_detections"],
        "incidents_with_repeat_detections": totals["incidents_with_repeats"] or 0,
        "recurring_fingerprints": fingerprints,
        "reopened_incidents": reopened,
        "correlation_groups": groups,
        "incidents_in_correlated_groups": sum(g["incidents"] for g in groups),
        "category_pairs": [
            {"category_a": a, "category_b": b, "groups": n}
            for (a, b), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


def _duration_stats(connection, prefix: str, params: list, end_column: str,
                    start_column: str, condition: str = "1 = 1",
                    extra: list | None = None) -> dict:
    """Mean/median seconds of ``end - start`` with explicit exclusions."""
    rows = connection.execute(
        prefix + f"SELECT (julianday({end_column}) - julianday({start_column})) * 86400.0 "
        f"AS seconds FROM f WHERE {condition}",
        [*params, *(extra or [])],
    ).fetchall()
    values, unparseable, negative = [], 0, 0
    for (seconds,) in rows:
        if seconds is None:
            unparseable += 1
        elif seconds < 0:
            negative += 1
        else:
            values.append(seconds)
    return {
        "mean_seconds": statistics.fmean(values) if values else None,
        "median_seconds": statistics.median(values) if values else None,
        "count": len(values),
        "eligible": len(rows),
        "excluded_missing_or_unparseable": unparseable,
        "excluded_negative": negative,
    }


def time_metrics(connection, filters: AnalyticsFilters) -> dict:
    prefix, params = _filtered(filters)
    return {
        "mttd": _duration_stats(connection, prefix, params, "created_at", "first_seen"),
        "mtta": _duration_stats(connection, prefix, params, "acknowledged_at",
                                "created_at", "acknowledged_at IS NOT NULL"),
        "mttr": _duration_stats(connection, prefix, params, "resolved_at", "created_at",
                                "status = ?", [STATUS_RESOLVED]),
        "mean_time_to_auto_recovery": _duration_stats(
            connection, prefix, params, "recovered_at", "created_at",
            "status = ?", [STATUS_RECOVERED]),
    }


def remediation_metrics(connection, filters: AnalyticsFilters) -> dict:
    if not _table_exists(connection, "remediation_actions"):
        return {"available": False,
                "reason": "No remediation tables yet (database not migrated)."}
    prefix, params = _filtered(filters)
    row = connection.execute(
        prefix + "SELECT COUNT(*) AS records, "
        "SUM(r.status = 'rejected') AS rejected, "
        "SUM(r.status <> 'rejected') AS approved, "
        "SUM(r.status = 'cancelled') AS cancelled, "
        "SUM(r.status = 'expired') AS expired, "
        "SUM(r.status = 'approved') AS awaiting_execution, "
        "SUM(r.executed_at IS NOT NULL) AS executed, "
        "SUM(r.status = 'execution_failed') AS execution_failed, "
        "SUM(r.status = 'verified') AS verified, "
        "SUM(r.status = 'verification_failed') AS verification_failed, "
        "SUM(r.status = 'executed') AS awaiting_verification "
        "FROM remediation_actions r JOIN f ON f.id = r.incident_id", params
    ).fetchone()
    counts = {key: row[key] or 0 for key in row.keys()}
    succeeded = counts["executed"] - counts["execution_failed"]
    verification_attempts = {
        r["status"]: r["n"] for r in connection.execute(
            prefix + "SELECT v.status, COUNT(*) AS n FROM remediation_verifications v "
            "JOIN remediation_actions r ON r.id = v.remediation_id "
            "JOIN f ON f.id = r.incident_id GROUP BY v.status", params
        )
    }
    by_action = [
        dict(r) for r in connection.execute(
            prefix + "SELECT r.action_id, COUNT(*) AS records, "
            "SUM(r.status <> 'rejected') AS approved, "
            "SUM(r.executed_at IS NOT NULL) AS executed, "
            "SUM(r.status = 'verified') AS verified "
            "FROM remediation_actions r JOIN f ON f.id = r.incident_id "
            "GROUP BY r.action_id ORDER BY records DESC, r.action_id", params
        )
    ]
    delays = [
        seconds for (seconds,) in connection.execute(
            prefix + "SELECT (julianday(r.executed_at) - julianday(r.decided_at)) * 86400.0 "
            "FROM remediation_actions r JOIN f ON f.id = r.incident_id "
            "WHERE r.executed_at IS NOT NULL", params
        )
        if seconds is not None and seconds >= 0
    ]
    return {
        "available": True,
        **counts,
        "execution_succeeded": succeeded,
        "approval_rate": _ratio(counts["approved"], counts["approved"] + counts["rejected"]),
        "execution_rate": _ratio(counts["executed"], counts["approved"]),
        "execution_success_rate": _ratio(succeeded, counts["executed"]),
        "verification_success_rate": _ratio(
            counts["verified"], counts["verified"] + counts["verification_failed"]),
        "verification_attempts": verification_attempts,
        "by_action": by_action,
        "mean_seconds_approval_to_execution": statistics.fmean(delays) if delays else None,
    }


def data_quality(connection, filters: AnalyticsFilters) -> dict:
    """How many records lack the inputs some metrics need."""
    where, params = filters.where()
    row = connection.execute(
        "SELECT COUNT(*) AS incidents, "
        "SUM(julianday(created_at) IS NULL) AS unparseable_created_at, "
        "SUM(julianday(first_seen) IS NULL) AS unparseable_first_seen, "
        "SUM(status = 'Resolved' AND julianday(resolved_at) IS NULL) "
        "AS resolved_without_timestamp, "
        "SUM(technical_category IS NULL OR technical_category = 'unknown') "
        "AS unknown_category "
        f"FROM incidents WHERE {where}", params
    ).fetchone()
    total_unfiltered = connection.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
    return {**{k: row[k] or 0 for k in row.keys()},
            "incidents_in_database": total_unfiltered}


def compute_analytics(filters: AnalyticsFilters | None = None,
                      granularity: str | None = None) -> dict:
    """Every analytics section for the filtered incidents, in one connection."""
    filters = filters or AnalyticsFilters()
    with transaction() as connection:
        return {
            "filters": filters,
            "summary": status_summary(connection, filters),
            "trend": incident_trend(connection, filters, granularity),
            "distribution": distribution(connection, filters),
            "top_services": top_services(connection, filters),
            "recurrence": recurrence(connection, filters),
            "time_metrics": time_metrics(connection, filters),
            "remediation": remediation_metrics(connection, filters),
            "data_quality": data_quality(connection, filters),
        }


def format_duration(seconds: float | None) -> str:
    """Human-readable duration; ``None`` becomes ``N/A``."""
    if seconds is None:
        return "N/A"
    seconds = int(round(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def format_rate(value: float | None) -> str:
    """Percentage, or ``N/A`` when the denominator was zero."""
    return "N/A" if value is None else f"{value:.0%}"
