"""Leakage-resistant adaptive resource visualization."""

from datetime import datetime, timedelta, UTC
from html import escape

from scripts.dashboard_ui import render_navigation

from analytics.history import query_history
from analytics.adaptive import (
    METRICS,
    LOOKBACK_HOURS,
    evaluate_metric,
    metric_value,
)

from scripts.dashboard_history import (
    HOSTNAME,
    LABELS,
    render_chart,
)


def collect_adaptive(*, now=None):
    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() != timedelta(0):
        raise ValueError("Adaptive evaluation time must be UTC")

    end = (now - timedelta(minutes=2)).replace(
        minute=0, second=0, microsecond=0
    )

    evaluation_start = end - timedelta(hours=1)

    start = evaluation_start - timedelta(
        hours=LOOKBACK_HOURS
    )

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
            raise RuntimeError("Incomplete adaptive history")

        seen = set()

        for record in result["records"]:
            timestamp = datetime.fromisoformat(
                record["started_at_utc"]
            )

            if not start <= timestamp < end:
                raise RuntimeError(
                    "Observation outside adaptive window"
                )

            minute = timestamp.replace(
                second=0, microsecond=0
            )

            if minute in seen:
                raise RuntimeError(
                    "Duplicate adaptive observation minute"
                )

            seen.add(minute)

        histories[collector] = result["records"]

    metrics = {}
    series = {}

    for metric, (collector, _) in METRICS.items():
        records = histories[collector]

        report = evaluate_metric(
            records,
            metric=metric,
            end=end.isoformat(),
        )

        values = [None] * 60

        for record in records:
            timestamp = datetime.fromisoformat(
                record["started_at_utc"]
            )

            if evaluation_start <= timestamp < end:
                slot = int(
                    (timestamp - evaluation_start)
                    .total_seconds() // 60
                )

                values[slot] = metric_value(
                    record, metric
                )

        if sum(v is not None for v in values) != (
            report["evaluation_coverage"]["valid_minute_slots"]
        ):
            raise RuntimeError("Adaptive coverage mismatch")

        metrics[metric] = report
        series[metric] = {"values": values}

    return {
        "adaptive_dashboard_version": 1,
        "hostname": HOSTNAME,
        "mode": "shadow",
        "hours": 1,
        "start_utc": evaluation_start.isoformat(),
        "end_utc": end.isoformat(),
        "metrics": metrics,
        "series": series,
        "notifications_sent": 0,
    }


def number(value, suffix=""):
    return (
        "Unavailable"
        if value is None
        else f"{value:.2f}{suffix}"
    )


def safe(value):
    return escape(str(value))


def render_metric(report, metric):
    item = report["metrics"][metric]
    baseline = item["baseline"]
    evaluated = item["evaluation"]
    coverage = item["evaluation_coverage"]

    ready = item["status"] == "ready"

    unit = "°C" if metric == "temperature_c" else "%"

    references = []

    if baseline["median"] is not None:
        references.append(
            (baseline["median"], "#2dd4bf")
        )

    if item["upper_threshold"] is not None:
        references.append(
            (item["upper_threshold"], "#f59e0b")
        )

    chart = render_chart(
        report,
        (metric,),
        unit=unit,
        reference_lines=references,
        anomaly_threshold=item["upper_threshold"],
    )

    anomaly_count = item["anomaly_count"]

    count_text = (
        "Not evaluated"
        if anomaly_count is None
        else str(anomaly_count)
    )

    if not ready:
        message = (
            "Baseline not ready. Measurements are descriptive "
            "only; anomaly detection is not yet available."
        )
    elif item["evaluation_status"] == "no_valid_data":
        message = "No valid evaluation measurements."
    elif item["evaluation_status"] == "partial_coverage":
        message = (
            "Partial coverage. Anomaly results apply only "
            "to available measurements."
        )
    else:
        message = "Baseline ready. Full evaluation coverage."

    anomalies = ""

    for event in item["anomalies"]:
        anomalies += (
            "<tr>"
            f'<td>{safe(event["started_at_utc"])}</td>'
            f'<td>{safe(number(event["value"], unit))}</td>'
            "</tr>"
        )

    event_table = ""

    if anomalies:
        event_table = f"""
<h3>Detected anomalies</h3>
<p>Showing {len(item["anomalies"])} of {anomaly_count}</p>
<table>
<thead><tr><th>Observed UTC</th><th>Value</th></tr></thead>
<tbody>{anomalies}</tbody>
</table>
"""

    return f"""
<section class="panel">
<h2>{safe(LABELS[metric])}</h2>
<p class="muted">{safe(message)}</p>

<div class="grid">
<div class="card">
<div>Baseline status</div>
<strong>{safe(item["status"].title())}</strong>
</div>
<div class="card">
<div>Qualifying training hours</div>
<strong>{item["qualifying_hours"]}/
{item["required_qualifying_hours"]}</strong>
</div>
<div class="card">
<div>Baseline median</div>
<strong>{safe(number(baseline["median"], unit))}</strong>
</div>
<div class="card">
<div>Upper threshold</div>
<strong>{safe(number(item["upper_threshold"], unit))}</strong>
</div>
<div class="card">
<div>Evaluation mean</div>
<strong>{safe(number(evaluated["mean"], unit))}</strong>
</div>
<div class="card">
<div>Evaluation maximum</div>
<strong>{safe(number(evaluated["maximum"], unit))}</strong>
</div>
<div class="card">
<div>Evaluation coverage</div>
<strong>{coverage["valid_minute_coverage_percent"]:.1f}%</strong>
</div>
<div class="card">
<div>Anomaly observations</div>
<strong>{safe(count_text)}</strong>
</div>
</div>

<p class="muted">
Training samples: {baseline["count"]} ·
MAD: {safe(number(baseline["mad"]))} ·
Minimum samples per qualifying hour:
{item["minimum_samples_per_hour"]}
</p>

<p>
<span style="color:#60a5fa">Observed value</span> ·
<span style="color:#2dd4bf">Baseline median</span> ·
<span style="color:#f59e0b">Upper threshold, if available</span> ·
<span style="color:#ef4444">Anomaly</span>
</p>

{chart}
{event_table}
</section>
"""


def render_adaptive(report):
    sections = "".join(
        render_metric(report, metric)
        for metric in report["metrics"]
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Infrastructure Intelligence | Adaptive Analytics</title>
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
.panel {{
    background: #19222e;
    border: 1px solid #303d4d;
    border-radius: 10px;
    padding: 20px;
    margin: 20px 0;
}}
.grid {{
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(200px, 1fr));
    gap: 12px;
}}
.card {{
    border: 1px solid #303d4d;
    border-radius: 8px;
    padding: 14px;
}}
.card strong {{
    display: block;
    font-size: 24px;
    margin-top: 8px;
}}
svg {{ width: 100%; height: auto; }}
table {{ width: 100%; border-collapse: collapse; }}
th, td {{
    text-align: left;
    padding: 10px;
    border-bottom: 1px solid #303d4d;
}}
</style>
</head>
<body>

{render_navigation("adaptive")}

<h1>Adaptive anomaly detection</h1>

<p class="muted">{safe(report["hostname"])} · Shadow mode · UTC</p>

<p>
Evaluation window:
{safe(report["start_utc"])} to {safe(report["end_utc"])}
</p>

<p class="muted">
The evaluation hour is excluded from baseline training.
Thresholds use robust historical statistics and minimum
deviation floors. Only elevated values are evaluated.
</p>

{sections}

<p class="muted">
Exploratory statistical detection, not a predictive
machine learning model. Notifications remain disabled.
</p>

<a href="/api/adaptive">View JSON data</a>

</body>
</html>"""
