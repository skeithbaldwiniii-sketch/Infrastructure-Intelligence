"""Read-only incident investigation dashboard."""

from datetime import datetime, timedelta, UTC
from html import escape

from scripts.dashboard_ui import render_navigation

from analytics.history import query_history
from analytics.incident_context import analyze_context
from analytics.connectivity import PROBES

from scripts.dashboard_history import ALLOWED_HOURS, HOSTNAME
from scripts.dashboard_network import probe_measurement


MAX_GROUPS = 50
MAX_CONTEXT = 3

PRIORITIES = (
    "attention",
    "review",
    "watch",
    "informational",
)


def collect_incidents(*, hours=24, now=None):
    if type(hours) is not int or hours not in ALLOWED_HOURS:
        raise ValueError("Unsupported incident history window")

    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() != timedelta(0):
        raise ValueError("Incident history time must be UTC")

    end = now.replace(
        second=0, microsecond=0
    ) - timedelta(minutes=2)

    start = end - timedelta(hours=hours)

    histories = {}

    for collector in ("system", "host_health", "network"):
        result = query_history(
            collector,
            hostname=HOSTNAME,
            start=start.isoformat(),
            end=end.isoformat(),
            limit=10000,
        )

        if result["truncated"]:
            raise RuntimeError("Incomplete incident history")

        histories[collector] = result["records"]

    report = analyze_context(
        histories["system"],
        histories["host_health"],
        histories["network"],
        max_groups=MAX_GROUPS,
        max_context_per_group=MAX_CONTEXT,
    )

    indexed = {
        item["snapshot_id"]: item
        for item in histories["network"]
    }

    for group in report["groups"]:
        for context in group["context"]:
            record = indexed[context["snapshot_id"]]

            if (
                record["started_at_utc"]
                != context["started_at_utc"]
            ):
                raise RuntimeError("Incident identity mismatch")

            measurements = {}

            for probe in PROBES:
                outcome, latency = probe_measurement(
                    record, probe
                )

                measurements[probe] = {
                    "outcome": outcome,
                    "latency_ms": latency,
                }

            context["network_measurements"] = measurements

    return {
        **report,
        "dashboard_incident_version": 1,
        "hostname": HOSTNAME,
        "hours": hours,
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "expected_minutes": hours * 60,
    }


def safe(value):
    return escape(str(value))


def number(value, unit=""):
    if value is None:
        return "Unavailable"

    return f"{value:.2f}{unit}"


def table(headers, rows):
    heading = "".join(
        f"<th>{safe(value)}</th>"
        for value in headers
    )

    body = "".join(
        "<tr>"
        + "".join(f"<td>{safe(value)}</td>" for value in row)
        + "</tr>"
        for row in rows
    )

    return (
        '<div class="table-wrap"><table>'
        f"<thead><tr>{heading}</tr></thead>"
        f"<tbody>{body}</tbody></table></div>"
    )


def render_context(context):
    system = context["system"]
    host = context.get("host_health") or {}
    hardware = host.get("hardware") or {}
    services = host.get("services") or {}
    flags = hardware.get("throttle_flags") or {}

    resources = table(
        ("Metric", "Value"),
        [
            ("CPU", number(system.get("cpu_percent"), "%")),
            ("Memory", number(system.get("memory_percent"), "%")),
            ("Disk", number(system.get("disk_percent"), "%")),
            ("Swap", number(system.get("swap_percent"), "%")),
            (
                "Temperature",
                number(hardware.get("temperature_c"), " °C"),
            ),
            (
                "Collection duration",
                number(
                    context.get("snapshot_duration_seconds"),
                    " s",
                ),
            ),
        ],
    )

    network = table(
        ("Probe", "Outcome", "Latency"),
        [
            (
                name,
                item["outcome"],
                number(item["latency_ms"], " ms"),
            )
            for name, item
            in context["network_measurements"].items()
        ],
    )

    service_table = table(
        ("Service", "Active state", "Substate"),
        [
            (
                name,
                item.get("active_state"),
                item.get("sub_state"),
            )
            for name, item in sorted(services.items())
            if isinstance(item, dict)
        ],
    )

    flag_table = table(
        ("Hardware flag", "Value"),
        sorted(flags.items()),
    )

    collectors = table(
        ("Collector", "Status"),
        context["collector_statuses"].items(),
    )

    return f"""
<section class="context">
<h3>{safe(context["started_at_utc"])}</h3>
<p class="muted">Snapshot: {safe(context["snapshot_id"])}</p>
<p>Status: {safe(context["snapshot_status"])}</p>

<div class="grid">
<div>
<h4>Resource measurements</h4>
{resources}
</div>
<div>
<h4>Concurrent network measurements</h4>
{network}
</div>
</div>

<h4>Service states</h4>
{service_table}

<h4>Hardware flags</h4>
{flag_table}

<h4>Collector outcomes</h4>
{collectors}
</section>
"""


def render_group(group):
    priority = group["priority"]

    if priority not in PRIORITIES:
        raise ValueError("Unknown incident priority")

    episodes = table(
        ("Probe", "Signal", "Observations", "Peak latency"),
        [
            (
                item["probe"],
                item["event_type"],
                item["observations"],
                number(item["peak_latency_ms"], " ms"),
            )
            for item in group["episodes"]
        ],
    )

    contexts = "".join(
        render_context(item)
        for item in group["context"]
    )

    probes = ", ".join(group["affected_probes"])

    return f"""
<details class="incident {priority}">
<summary>
<strong>{safe(priority.upper())}</strong> ·
{safe(group["first_observed_utc"])} ·
{safe(probes)} ·
{group["affected_snapshots"]} observations
</summary>

<p>First observed: {safe(group["first_observed_utc"])}</p>
<p>Last observed: {safe(group["last_observed_utc"])}</p>
<p>Observed span:
{number(group["observed_span_seconds"], " seconds")}</p>
<p>Closing reason: {safe(group["closing_reason"])}</p>

{episodes}

<p class="muted">
Displaying {group["context_displayed"]}
of {group["context_observations"]} contextual observations.
</p>

{contexts}
</details>
"""


def render_incidents(report):
    controls = " ".join(
        f'<a class="range '
        f'{"selected" if hours == report["hours"] else ""}" '
        f'href="/incidents?hours={hours}">{hours}h</a>'
        for hours in ALLOWED_HOURS
    )

    cards = "".join(
        f'<div class="card {priority}">'
        f'<div>{safe(priority.title())}</div>'
        f'<strong>{report["groups_by_priority"][priority]}</strong>'
        '</div>'
        for priority in PRIORITIES
    )

    comparison = table(
        ("Metric", "Affected mean", "Unaffected mean"),
        [
            (
                field.replace("_", " "),
                number(
                    report["affected"]["metrics"][field]["mean"]
                ),
                number(
                    report["unaffected"]["metrics"][field]["mean"]
                ),
            )
            for field in report["affected"]["metrics"]
        ],
    )

    groups = "".join(
        render_group(group)
        for group in report["groups"]
    )

    if not groups:
        if report["aligned_snapshots"] == 0:
            groups = "<p>No observations available.</p>"
        else:
            groups = "<p>No incident groups detected.</p>"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Infrastructure Intelligence | Incidents</title>
<style>
body {{
    background: #10151d;
    color: #e2e8f0;
    font-family: system-ui, sans-serif;
    max-width: 1200px;
    margin: auto;
    padding: 24px;
}}
a {{ color: #93c5fd; }}
.muted {{ color: #a0aec0; overflow-wrap: anywhere; }}
.grid {{
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(min(100%, 280px), 1fr));
    gap: 12px;
}}
.card, .incident, .panel {{
    background: #19222e;
    border: 1px solid #303d4d;
    border-radius: 8px;
    padding: 16px;
    margin: 12px 0;
}}
.card strong {{ display: block; font-size: 30px; }}
.attention {{ border-left: 4px solid #ef4444; }}
.review {{ border-left: 4px solid #fb923c; }}
.watch {{ border-left: 4px solid #fbbf24; }}
.informational {{ border-left: 4px solid #64748b; }}
.range {{
    display: inline-block;
    padding: 8px 18px;
    border: 1px solid #303d4d;
    border-radius: 6px;
    text-decoration: none;
}}
.selected {{ background: #303d4d; color: white; }}
summary {{ cursor: pointer; overflow-wrap: anywhere; }}
.context {{ border-top: 1px solid #303d4d; }}
.table-wrap {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{
    text-align: left;
    padding: 10px;
    border-bottom: 1px solid #303d4d;
}}
</style>
</head>
<body>

{render_navigation("incidents", hours=report["hours"])}

<h1>Incident investigation</h1>
<p class="muted">{safe(report["hostname"])} · UTC</p>
<nav>{controls}</nav>

<p class="muted">
{safe(report["start_utc"])} to {safe(report["end_utc"])}
</p>

<p>
Aligned snapshots: {report["aligned_snapshots"]} ·
Expected minutes: {report["expected_minutes"]} ·
Affected snapshots: {report["affected"]["snapshots"]}
</p>

<div class="grid">{cards}</div>

<section class="panel">
<h2>Affected versus unaffected observations</h2>
{comparison}
<p class="muted">
Associations are descriptive, not evidence of causation.
</p>
</section>

<h2>Incident groups</h2>
<p class="muted">
Displaying {report["groups_displayed"]}
of {report["incident_groups"]} incident groups.
Expand a record to inspect its evidence.
</p>

{groups}

<p class="muted">
Exploratory classifications. These incident groups are
distinct from persistent availability alerts.
</p>

<a href="/api/incidents?hours={report["hours"]}">
View JSON data
</a>
</body>
</html>"""
