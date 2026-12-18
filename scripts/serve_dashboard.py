"""Read-only Infrastructure Intelligence web dashboard."""

import socket
import json

from datetime import datetime, timedelta, UTC
from html import escape

from scripts.dashboard_ui import render_navigation
from http.server import BaseHTTPRequestHandler

from scripts.dashboard_server import DashboardServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from scripts.dashboard_operations import (
    collect_operations,
    render_operations,
)

from scripts.dashboard_adaptive import (
    collect_adaptive,
    render_adaptive,
)

from scripts.dashboard_incidents import (
    collect_incidents,
    render_incidents,
)

from scripts.dashboard_network import (
    collect_network,
    render_network,
)

from scripts.dashboard_history import (
    collect_history,
    render_history,
)

from analytics.history import query_history
from analytics.health_report import build_health_report
from analytics.alert_store import inspect_store


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ALERT_STORE = PROJECT_ROOT / "data/alerts/alerts.sqlite3"

HOSTNAME = socket.gethostname()
BIND_ADDRESS = "127.0.0.1"
PORT = 8765


def collect_dashboard(*, now=None):
    now = datetime.now(UTC) if now is None else now

    end = now.replace(
        second=0, microsecond=0
    ) - timedelta(minutes=2)

    start = end - timedelta(hours=1)

    histories = {}

    for collector in ("system", "host_health", "network"):
        result = query_history(
            collector,
            hostname=HOSTNAME,
            start=start.isoformat(),
            end=end.isoformat(),
            limit=1000,
        )

        if result["truncated"]:
            raise RuntimeError("Incomplete dashboard history")

        histories[collector] = result["records"]

    health = build_health_report(
        histories["system"],
        histories["host_health"],
        histories["network"],
        hostname=HOSTNAME,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    latest = query_history(
        "network",
        hostname=HOSTNAME,
        end=now.isoformat(),
        limit=1,
    )["records"]

    freshness = {
        "status": "unavailable",
        "age_seconds": None,
        "collector_status": None,
        "latest_utc": None,
    }

    if latest:
        record = latest[-1]

        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        age = (now - timestamp).total_seconds()

        freshness = {
            "status": "stale" if age > 180 else "fresh",
            "age_seconds": age,
            "collector_status": record["collector_status"],
            "latest_utc": timestamp.isoformat(),
        }

    alerts = inspect_store(ALERT_STORE)

    return {
        "dashboard_version": 1,
        "hostname": HOSTNAME,
        "generated_at_utc": now.isoformat(),
        "freshness": freshness,
        "health": health,
        "alerts": alerts,
    }


def display(value, suffix="", decimals=2):
    if value is None:
        return "Unavailable"

    return f"{value:.{decimals}f}{suffix}"


def safe(value):
    return escape(str(value))


def metric_card(label, value, detail=""):
    return (
        '<div class="metric">'
        f'<div class="label">{safe(label)}</div>'
        f'<div class="value">{safe(value)}</div>'
        f'<div class="detail">{safe(detail)}</div>'
        '</div>'
    )


def render_page(data):
    health = data["health"]
    resources = health["resources"]
    hardware = health["hardware"]
    alerts = data["alerts"]
    freshness = data["freshness"]

    cards = "".join([
        metric_card(
            "CPU utilization",
            display(resources["cpu_percent"]["mean"], "%"),
            "Hourly average",
        ),
        metric_card(
            "Memory utilization",
            display(resources["memory_percent"]["mean"], "%"),
            "Hourly average",
        ),
        metric_card(
            "CPU temperature",
            display(hardware["temperature_c"]["mean"], " °C"),
            "Hourly average",
        ),
        metric_card(
            "Disk utilization",
            display(resources["disk_percent"]["mean"], "%"),
            "Hourly average",
        ),
        metric_card(
            "Telemetry freshness",
            freshness["status"].upper(),
            display(freshness["age_seconds"], " seconds"),
        ),
        metric_card(
            "Unresolved shadow alerts",
            alerts["unresolved_alerts"],
            "Last processed checkpoint",
        ),
        metric_card(
            "Verified alert source hours",
            alerts["verified_source_hours"],
            "Cumulative history",
        ),
        metric_card(
            "Hourly health assessment",
            health["assessment"].replace("_", " ").title(),
            f'{health["window"]["observations"]} observations',
        ),
    ])

    services = ""

    for name, service in health["services"].items():
        outcomes = service["outcomes"]
        total = sum(outcomes.values())
        expected = outcomes.get("expected", 0)

        compliance = (
            100 * expected / total if total else None
        )

        services += (
            "<tr>"
            f"<td>{safe(name)}</td>"
            f"<td>{safe(service['expected_state'])}</td>"
            f"<td>{safe(display(compliance, '%'))}</td>"
            "</tr>"
        )

    probes = ""

    for name, probe in health["connectivity"].items():
        probes += (
            "<tr>"
            f"<td>{safe(name)}</td>"
            f"<td>{safe(display(probe['success_rate_percent'], '%'))}</td>"
            f"<td>{safe(display(probe['median_ms'], ' ms'))}</td>"
            f"<td>{safe(display(probe['p95_ms'], ' ms'))}</td>"
            f"<td>{safe(probe['slow_observations'])}</td>"
            "</tr>"
        )

    priority = health["incidents"]["groups_by_priority"]

    incidents = "".join(
        metric_card(name.title(), priority[name])
        for name in ("informational", "watch", "review", "attention")
    )

    warning = ""

    if (
        freshness["status"] != "fresh"
        or freshness["collector_status"] != "collected"
        or health["window"]["coverage_warning"]
    ):
        warning = (
            '<p class="warning">'
            'Telemetry freshness, collection quality or '
            'observation coverage requires review.'
            '</p>'
        )

    style = """
    body {
        background: #10151d;
        color: #e2e8f0;
        font-family: system-ui, sans-serif;
        max-width: 1200px;
        margin: auto;
        padding: 24px;
    }
    h1 { margin-bottom: 4px; }
    h2 { margin-top: 32px; font-size: 20px; }
    .muted, .label, .detail { color: #a0aec0; }
    .grid {
        display: grid;
        grid-template-columns:
            repeat(auto-fit, minmax(210px, 1fr));
        gap: 12px;
    }
    .metric {
        background: #19222e;
        border: 1px solid #303d4d;
        border-radius: 10px;
        padding: 18px;
    }
    .value {
        font-size: 28px;
        font-weight: 600;
        margin: 8px 0;
    }
    .detail { font-size: 13px; }
    .table-wrap { overflow-x: auto; }
    table {
        width: 100%;
        border-collapse: collapse;
        background: #19222e;
    }
    th, td {
        padding: 12px;
        text-align: left;
        border-bottom: 1px solid #303d4d;
    }
    .warning {
        color: #fbbf24;
        padding: 12px;
        border: 1px solid #a16207;
    }
    a { color: #93c5fd; }
    footer { margin-top: 32px; font-size: 13px; }
    """

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Infrastructure Intelligence</title>
<style>{style}</style>
</head>
<body>
<h1>Infrastructure Intelligence</h1>
<p class="muted">{safe(data["hostname"])} · Read-only monitoring</p>
<p class="muted">Generated: {safe(data["generated_at_utc"])}</p>
{warning}

{render_navigation("overview")}

<h2>Infrastructure overview</h2>
<div class="grid">{cards}</div>
<p class="muted">
Resource window: {safe(health["window"]["start_utc"])}
to {safe(health["window"]["end_utc"])}
</p>

<h2>Service state compliance</h2>
<div class="table-wrap">
<table>
<thead>
<tr><th>Service</th><th>Expected state</th>
<th>Compliance</th></tr>
</thead>
<tbody>{services}</tbody>
</table>
</div>

<h2>Network performance</h2>
<div class="table-wrap">
<table>
<thead>
<tr><th>Probe</th><th>Success rate</th>
<th>Median</th><th>P95</th><th>Slow observations</th></tr>
</thead>
<tbody>{probes}</tbody>
</table>
</div>

<h2>Hourly incident priorities</h2>
<div class="grid">{incidents}</div>

<h2>Persistent shadow monitoring</h2>
<p>Processed observations: {safe(alerts["processed_snapshots"])}</p>
<p>Alerts opened: {safe(alerts["alerts_opened"])}</p>
<p>Alerts recovered: {safe(alerts["alerts_recovered"])}</p>
<p>Processed through: {safe(alerts["source_end_utc"])}</p>
<p>Notifications: Disabled</p>

<footer class="muted">
Refreshes every 60 seconds. All timestamps are UTC.
<a href="/api/health">View JSON data</a>
</footer>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def respond(self, status, body, content_type):
        payload = body.encode("utf-8")

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.headers.get("Host") not in {
            f"127.0.0.1:{PORT}",
            f"localhost:{PORT}",
        }:
            self.respond(400, "Invalid host", "text/plain")
            return

        route = urlsplit(self.path).path

        if route not in (
            "/", "/api/health", "/history", "/api/history",
            "/network", "/api/network",
            "/incidents", "/api/incidents",
            "/adaptive", "/api/adaptive",
            "/operations", "/api/operations"
        ):
            self.respond(404, "Not found", "text/plain")
            return

        network = route in ("/network", "/api/network")
        operations = route in ("/operations", "/api/operations")
        adaptive = route in ("/adaptive", "/api/adaptive")
        incidents = route in ("/incidents", "/api/incidents")
        historical = (
            incidents or network
            or route in ("/history", "/api/history")
        )

        if historical:
            try:
                parameters = parse_qs(
                    urlsplit(self.path).query,
                    keep_blank_values=True,
                    max_num_fields=32,
                )

                selected = parameters.get("hours", ["24" if incidents else "1"])

                if len(selected) != 1 or selected[0] not in {
                    "1", "6", "24"
                }:
                    raise ValueError("Invalid history window")

                hours = int(selected[0])

            except ValueError:
                self.respond(400, "Invalid history window", "text/plain")
                return

        try:
            if operations:
                data = collect_operations()
            elif adaptive:
                data = collect_adaptive()
            elif incidents:
                data = collect_incidents(hours=hours)
            elif network:
                data = collect_network(hours=hours)
            elif historical:
                data = collect_history(hours=hours)
            else:
                data = collect_dashboard()

            if route in (
                "/api/health", "/api/history",
                "/api/network", "/api/incidents", "/api/adaptive",
                "/api/operations"
            ):
                body = json.dumps(
                    data, indent=2, allow_nan=False
                )
                content_type = "application/json; charset=utf-8"
            else:
                if operations:
                    body = render_operations(data)
                elif adaptive:
                    body = render_adaptive(data)
                elif incidents:
                    body = render_incidents(data)
                elif network:
                    body = render_network(data)
                elif historical:
                    body = render_history(data)
                else:
                    body = render_page(data)
                content_type = "text/html; charset=utf-8"

        except Exception as exc:
            self.log_error("Dashboard data unavailable: %s", exc)
            self.respond(
                503,
                "Dashboard data temporarily unavailable",
                "text/plain",
            )
            return

        self.respond(200, body, content_type)


def main():
    with DashboardServer(
        (BIND_ADDRESS, PORT),
        DashboardHandler,
    ) as server:
        print(
            f"Dashboard listening on http://{BIND_ADDRESS}:{PORT}",
            flush=True,
        )

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nDashboard stopped.")


if __name__ == "__main__":
    main()
