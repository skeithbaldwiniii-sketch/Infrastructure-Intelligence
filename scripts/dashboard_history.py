"""Bounded historical resource visualization."""

import socket
import math

from datetime import datetime, timedelta, UTC
from html import escape

from scripts.dashboard_ui import render_navigation

from analytics.history import query_history
from analytics.adaptive import METRICS, metric_value


ALLOWED_HOURS = (1, 6, 24)
HOSTNAME = socket.gethostname()

LABELS = {
    "cpu_percent": "CPU utilization",
    "memory_percent": "Memory utilization",
    "temperature_c": "CPU temperature",
}

COLORS = {
    "cpu_percent": "#60a5fa",
    "memory_percent": "#2dd4bf",
    "temperature_c": "#fbbf24",
}


def collect_history(*, hours=1, now=None):
    if type(hours) is not int or hours not in ALLOWED_HOURS:
        raise ValueError("Unsupported history window")

    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() != timedelta(0):
        raise ValueError("History time must be UTC")

    end = now.replace(
        second=0, microsecond=0
    ) - timedelta(minutes=2)

    start = end - timedelta(hours=hours)
    slots = hours * 60

    histories = {}

    for collector in ("system", "host_health"):
        result = query_history(
            collector,
            hostname=HOSTNAME,
            start=start.isoformat(),
            end=end.isoformat(),
            limit=10000,
        )

        if result["truncated"]:
            raise RuntimeError("Incomplete historical data")

        indexed = {}

        for record in result["records"]:
            timestamp = datetime.fromisoformat(
                record["started_at_utc"]
            )

            if not start <= timestamp < end:
                raise RuntimeError("Observation outside history window")

            index = int(
                (timestamp - start).total_seconds() // 60
            )

            if index in indexed:
                raise RuntimeError("Duplicate observation minute")

            indexed[index] = record

        histories[collector] = indexed

    series = {}

    for metric, (collector, _) in METRICS.items():
        indexed = histories[collector]

        values = [
            metric_value(indexed[i], metric)
            if i in indexed else None
            for i in range(slots)
        ]

        valid = [
            value for value in values
            if value is not None
        ]

        series[metric] = {
            "values": values,
            "expected_slots": slots,
            "observed_slots": len(indexed),
            "valid_slots": len(valid),
            "coverage_percent": 100 * len(valid) / slots,
            "minimum": min(valid) if valid else None,
            "maximum": max(valid) if valid else None,
            "mean": (
                math.fsum(valid) / len(valid)
                if valid else None
            ),
        }

    return {
        "history_version": 1,
        "hostname": HOSTNAME,
        "hours": hours,
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "interval_seconds": 60,
        "series": series,
    }


def render_chart(
    report,
    metrics,
    *,
    unit,
    colors=None,
    reference_lines=(),
    anomaly_threshold=None,
):
    colors = COLORS if colors is None else colors

    width = 1000
    height = 280

    left, right = 65, 975
    top, bottom = 20, 235

    all_values = [
        value
        for metric in metrics
        for value in report["series"][metric]["values"]
        if value is not None
    ]

    if not all_values:
        return '<p class="muted">No valid measurements.</p>'

    all_values.extend(
        value for value, _ in reference_lines
    )

    if unit == "%":
        lower = 0
        upper = max(
            25, math.ceil(max(all_values) / 10) * 10
        )
    elif unit == " ms":
        lower = 0
        upper = max(
            10,
            math.ceil(max(all_values) / 10) * 10,
        )
    else:
        lower = math.floor(min(all_values) / 5) * 5 - 5
        upper = math.ceil(max(all_values) / 5) * 5 + 5

    slots = report["hours"] * 60

    def x(index):
        return left + index / max(1, slots - 1) * (right - left)

    def y(value):
        return bottom - (
            (value - lower) / (upper - lower)
        ) * (bottom - top)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" '
        'role="img" aria-label="Historical resource chart">'
    ]

    for step in range(5):
        value = lower + (upper - lower) * step / 4
        position = y(value)

        parts.append(
            f'<line x1="{left}" y1="{position:.2f}" '
            f'x2="{right}" y2="{position:.2f}" '
            'stroke="#303d4d"/>'
        )

        parts.append(
            f'<text x="{left - 10}" y="{position + 4:.2f}" '
            'text-anchor="end" fill="#a0aec0" font-size="12">'
            f'{value:.1f}{escape(unit)}</text>'
        )

    start = datetime.fromisoformat(report["start_utc"])

    for step in range(5):
        index = round((slots - 1) * step / 4)
        timestamp = start + timedelta(minutes=index)

        parts.append(
            f'<text x="{x(index):.2f}" y="260" '
            'text-anchor="middle" fill="#a0aec0" font-size="12">'
            f'{timestamp:%H:%M}</text>'
        )

    for value, color in reference_lines:
        position = y(value)

        parts.append(
            f'<line class="reference-line" '
            f'x1="{left}" y1="{position:.2f}" '
            f'x2="{right}" y2="{position:.2f}" '
            f'stroke="{color}" stroke-width="1.5" '
            'stroke-dasharray="6 4"/>'
        )

    for metric in metrics:
        color = colors[metric]
        values = report["series"][metric]["values"]
        segment = []

        def flush():
            if len(segment) == 1:
                px, py = segment[0]

                parts.append(
                    f'<circle cx="{px:.2f}" cy="{py:.2f}" '
                    f'r="3" fill="{color}"/>'
                )

            elif len(segment) > 1:
                coordinates = " ".join(
                    f"{px:.2f},{py:.2f}"
                    for px, py in segment
                )

                parts.append(
                    f'<polyline points="{coordinates}" '
                    f'fill="none" stroke="{color}" '
                    'stroke-width="2" '
                    'stroke-linejoin="round"/>'
                )

            segment.clear()

        for index, value in enumerate(values):
            if value is None:
                flush()
            else:
                segment.append((x(index), y(value)))

        flush()

        if anomaly_threshold is not None:
            for index, value in enumerate(values):
                if (
                    value is not None
                    and value >= anomaly_threshold
                ):
                    parts.append(
                        f'<circle class="anomaly-marker" '
                        f'cx="{x(index):.2f}" '
                        f'cy="{y(value):.2f}" '
                        'r="4" fill="#ef4444"/>'
                    )

    parts.append("</svg>")

    return "".join(parts)


def render_history(report):
    def number(value):
        return "Unavailable" if value is None else f"{value:.2f}"

    controls = " ".join(
        f'<a class="range {"selected" if hours == report["hours"] else ""}" '
        f'href="/history?hours={hours}">{hours}h</a>'
        for hours in ALLOWED_HOURS
    )

    rows = ""

    for metric, details in report["series"].items():
        unit = "°C" if metric == "temperature_c" else "%"

        rows += (
            "<tr>"
            f'<td style="color:{COLORS[metric]}">'
            f'{escape(LABELS[metric])}</td>'
            f'<td>{number(details["minimum"])}</td>'
            f'<td>{number(details["mean"])}</td>'
            f'<td>{number(details["maximum"])}</td>'
            f'<td>{unit}</td>'
            f'<td>{details["valid_slots"]}/'
            f'{details["expected_slots"]}</td>'
            f'<td>{details["coverage_percent"]:.2f}%</td>'
            "</tr>"
        )

    utilization = render_chart(
        report,
        ("cpu_percent", "memory_percent"),
        unit="%",
    )

    temperature = render_chart(
        report,
        ("temperature_c",),
        unit="°C",
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Infrastructure Intelligence | Resource History</title>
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
    padding: 12px;
    border-bottom: 1px solid #303d4d;
}}
</style>
</head>
<body>
{render_navigation("history", hours=report["hours"])}
<h1>Historical resource analysis</h1>
<p class="muted">{escape(report["hostname"])} · UTC</p>
<nav>{controls}</nav>
<p class="muted">
{escape(report["start_utc"])} to {escape(report["end_utc"])}
</p>

<section class="panel">
<h2>Resource utilization</h2>
<p>
<span style="color:#60a5fa">CPU utilization</span> ·
<span style="color:#2dd4bf">Memory utilization</span>
</p>
{utilization}
</section>

<section class="panel">
<h2>CPU temperature</h2>
<p style="color:#fbbf24">Temperature (°C)</p>
{temperature}
</section>

<section class="panel">
<h2>Descriptive statistics and coverage</h2>
<div class="table-wrap">
<table>
<thead>
<tr>
<th>Metric</th><th>Minimum</th><th>Mean</th>
<th>Maximum</th><th>Unit</th><th>Valid slots</th>
<th>Coverage</th>
</tr>
</thead>
<tbody>{rows}</tbody>
</table>
</div>
</section>

<p class="muted">
Missing or invalid observations are shown as gaps.
Vertical scales adjust to the selected window.
Refreshes every 60 seconds.
</p>
<a href="/api/history?hours={report["hours"]}">View JSON data</a>
</body>
</html>"""
