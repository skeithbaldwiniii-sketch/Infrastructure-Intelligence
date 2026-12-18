"""Historical connectivity visualization and outcome coverage."""

from datetime import datetime, timedelta, UTC
from html import escape

from scripts.dashboard_ui import render_navigation

from analytics.history import query_history
from analytics.connectivity import PROBES
from analytics.robust import describe_robust

from scripts.dashboard_history import (
    ALLOWED_HOURS,
    HOSTNAME,
    render_chart,
)


LABELS = {
    "local_dns": "Local DNS",
    "external_dns": "External DNS",
    "gateway": "Gateway",
    "external_ipv4": "External IPv4",
    "external_ipv6": "External IPv6",
}

COLORS = {
    "local_dns": "#2dd4bf",
    "external_dns": "#60a5fa",
    "gateway": "#c084fc",
    "external_ipv4": "#60a5fa",
    "external_ipv6": "#fbbf24",
}


def probe_measurement(record, probe):
    if record.get("collector_status") != "collected":
        return "unknown", None

    data = record.get("data")

    if not isinstance(data, dict):
        return "unknown", None

    result = data.get(probe)

    if not isinstance(result, dict):
        return "unknown", None

    status = result.get("status")

    if status == "failed":
        return "failed", None

    if status != "ok":
        return "unknown", None

    from math import isfinite

    field, _ = PROBES[probe]
    value = result.get(field)

    if (
        type(value) not in (int, float)
        or not isfinite(value)
        or value < 0
    ):
        return "success", None

    return "success", value


def collect_network(*, hours=1, now=None):
    if type(hours) is not int or hours not in ALLOWED_HOURS:
        raise ValueError("Unsupported network history window")

    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() != timedelta(0):
        raise ValueError("Network history time must be UTC")

    end = now.replace(
        second=0, microsecond=0
    ) - timedelta(minutes=2)

    start = end - timedelta(hours=hours)
    slots = hours * 60

    history = query_history(
        "network",
        hostname=HOSTNAME,
        start=start.isoformat(),
        end=end.isoformat(),
        limit=10000,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete network history")

    indexed = {}

    for record in history["records"]:
        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        if not start <= timestamp < end:
            raise RuntimeError("Observation outside network window")

        index = int(
            (timestamp - start).total_seconds() // 60
        )

        if index in indexed:
            raise RuntimeError("Duplicate network observation minute")

        indexed[index] = record

    series = {}

    for probe, (_, threshold) in PROBES.items():
        values = []
        outcomes = []

        for index in range(slots):
            if index not in indexed:
                outcome, value = "missing", None
            else:
                outcome, value = probe_measurement(
                    indexed[index], probe
                )

            outcomes.append(outcome)
            values.append(value)

        counts = {
            outcome: outcomes.count(outcome)
            for outcome in (
                "success",
                "failed",
                "unknown",
                "missing",
            )
        }

        stats = describe_robust(values)

        valid = stats["count"]
        assessed = counts["success"] + counts["failed"]

        series[probe] = {
            "values": values,
            "outcomes": outcomes,
            "counts": counts,
            "expected_slots": slots,
            "observed_slots": len(indexed),
            "valid_slots": valid,
            "coverage_percent": 100 * valid / slots,
            "success_rate_percent": (
                100 * counts["success"] / assessed
                if assessed else None
            ),
            "threshold_ms": threshold,
            "slow_observations": sum(
                value is not None and value >= threshold
                for value in values
            ),
            "statistics": stats,
        }

    return {
        "network_history_version": 1,
        "hostname": HOSTNAME,
        "hours": hours,
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "interval_seconds": 60,
        "series": series,
    }


def render_network(report):
    def number(value, suffix=""):
        return (
            "Unavailable"
            if value is None
            else f"{value:.2f}{suffix}"
        )

    controls = " ".join(
        f'<a class="range '
        f'{"selected" if hours == report["hours"] else ""}" '
        f'href="/network?hours={hours}">{hours}h</a>'
        for hours in ALLOWED_HOURS
    )

    rows = ""

    for probe, item in report["series"].items():
        stats = item["statistics"]

        rows += (
            "<tr>"
            f"<td>{escape(LABELS[probe])}</td>"
            f'<td>{number(item["success_rate_percent"], "%")}</td>'
            f'<td>{number(stats["median"])}</td>'
            f'<td>{number(stats["p95"])}</td>'
            f'<td>{number(stats["p99"])}</td>'
            f'<td>{number(stats["maximum"])}</td>'
            f'<td>{item["slow_observations"]}</td>'
            f'<td>{item["counts"]["failed"]}</td>'
            f'<td>{item["counts"]["unknown"]}</td>'
            f'<td>{item["counts"]["missing"]}</td>'
            f'<td>{item["coverage_percent"]:.2f}%</td>'
            "</tr>"
        )

    sections = ""

    for title, probes in (
        ("Local DNS response latency", ("local_dns",)),
        ("External DNS response latency", ("external_dns",)),
        ("Gateway latency", ("gateway",)),
        (
            "External IPv4 and IPv6 latency",
            ("external_ipv4", "external_ipv6"),
        ),
    ):
        chart = render_chart(
            report,
            probes,
            unit=" ms",
            colors=COLORS,
        )

        legend = " · ".join(
            f'<span style="color:{COLORS[probe]}">'
            f'{escape(LABELS[probe])}'
            f' — slow threshold: '
            f'{report["series"][probe]["threshold_ms"]:g} ms'
            '</span>'
            for probe in probes
        )

        sections += (
            '<section class="panel">'
            f'<h2>{escape(title)}</h2>'
            f'<p>{legend}</p>'
            f'{chart}'
            '</section>'
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Infrastructure Intelligence | Network History</title>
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
.muted {{ color: #a0aec0; }}
.range {{
    display: inline-block;
    padding: 8px 18px;
    border: 1px solid #303d4d;
    border-radius: 6px;
    text-decoration: none;
}}
.selected {{ background: #303d4d; color: white; }}
.panel {{
    background: #19222e;
    border: 1px solid #303d4d;
    border-radius: 10px;
    padding: 16px;
    margin: 18px 0;
}}
svg {{ width: 100%; height: auto; }}
.table-wrap {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{
    text-align: left;
    padding: 10px;
    border-bottom: 1px solid #303d4d;
    white-space: nowrap;
}}
</style>
</head>
<body>
{render_navigation("network", hours=report["hours"])}

<h1>Historical network analysis</h1>
<p class="muted">{escape(report["hostname"])} · UTC</p>
<nav>{controls}</nav>

<p class="muted">
{escape(report["start_utc"])} to {escape(report["end_utc"])}
</p>

<section class="panel">
<h2>Connectivity performance</h2>
<div class="table-wrap">
<table>
<thead>
<tr>
<th>Probe</th>
<th>Success</th>
<th>Median ms</th>
<th>P95 ms</th>
<th>P99 ms</th>
<th>Max ms</th>
<th>Slow</th>
<th>Failed</th>
<th>Unknown</th>
<th>Missing</th>
<th>Latency coverage</th>
</tr>
</thead>
<tbody>{rows}</tbody>
</table>
</div>
<p class="muted">
Success rates use assessed outcomes only.
Latency coverage uses all expected observation minutes.
</p>
</section>

{sections}

<p class="muted">
Failed, missing and invalid latency measurements
are not represented as zero.
Chart scales vary between panels.
Refreshes every 60 seconds.
</p>

<a href="/api/network?hours={report["hours"]}">View JSON data</a>
</body>
</html>"""
