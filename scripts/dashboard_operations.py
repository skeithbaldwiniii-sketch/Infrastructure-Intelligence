"""Read-only infrastructure automation and backup monitoring."""

import re
import shutil
import stat
import subprocess

from datetime import datetime, UTC
from pathlib import Path
from html import escape

from scripts.dashboard_ui import render_navigation

from scripts.dashboard_incidents import table


PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKUP_ROOT = Path.home() / "infrastructure_backups"

COMPONENTS = (
    "telemetry",
    "aggregation",
    "alerts",
    "backup",
)

BACKUP_TYPES = {
    "telemetry": (
        "rolling",
        "telemetry",
        ("telemetry.sqlite3", "verification.json", "SHA256SUMS"),
    ),
    "aggregates": (
        "archive",
        "aggregates",
        ("aggregates.sqlite3", "verification.json"),
    ),
    "alerts": (
        "alerts",
        "alerts",
        ("alerts.sqlite3", "verification.json", "SHA256SUMS"),
    ),
}

PROPERTIES = (
    "LoadState",
    "ActiveState",
    "SubState",
    "UnitFileState",
    "Result",
    "ExecMainStatus",
    "ExecMainExitTimestamp",
    "LastTriggerUSec",
    "NextElapseUSecRealtime",
)


def inspect_unit(unit):
    allowed = {
        f"infrastructure-{name}.{kind}"
        for name in COMPONENTS
        for kind in ("service", "timer")
    }

    if unit not in allowed:
        raise ValueError("Unsupported infrastructure unit")

    try:
        result = subprocess.run(
            [
                "systemctl",
                "show",
                "--no-pager",
                "--property=" + ",".join(PROPERTIES),
                unit,
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )

    except (OSError, subprocess.TimeoutExpired):
        return {
            "unit": unit,
            "available": False,
            "properties": {},
        }

    properties = {}

    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")

        if separator and key in PROPERTIES:
            properties[key] = value

    return {
        "unit": unit,
        "available": (
            result.returncode == 0
            and properties.get("LoadState") == "loaded"
        ),
        "properties": properties,
    }


def inspect_backup(root, prefix, required, *, now):
    root = Path(root)

    pattern = re.compile(
        rf"{re.escape(prefix)}_"
        r"(\d{8}T\d{6}Z)_[a-zA-Z0-9_]+"
    )

    report = {
        "bundle_count": 0,
        "latest_bundle": None,
        "created_at_utc": None,
        "age_hours": None,
        "status": "unavailable",
        "missing_files": [],
        "independently_reverified": False,
    }

    if not root.exists():
        return report

    if root.is_symlink() or not root.is_dir():
        report["status"] = "unsafe_directory"
        return report

    candidates = []

    for path in root.iterdir():
        match = pattern.fullmatch(path.name)

        if match is None:
            continue

        try:
            timestamp = datetime.strptime(
                match.group(1),
                "%Y%m%dT%H%M%SZ",
            ).replace(tzinfo=UTC)

        except ValueError:
            continue

        candidates.append((timestamp, path))

    report["bundle_count"] = len(candidates)

    if not candidates:
        return report

    timestamp, latest = max(
        candidates,
        key=lambda item: (item[0], item[1].name),
    )

    report["latest_bundle"] = latest.name
    report["created_at_utc"] = timestamp.isoformat()
    report["age_hours"] = (
        now - timestamp
    ).total_seconds() / 3600

    if latest.is_symlink() or not latest.is_dir():
        report["status"] = "unsafe_bundle"
        return report

    missing = []

    for name in required:
        path = latest / name

        try:
            info = path.lstat()

        except FileNotFoundError:
            missing.append(name)
            continue

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size == 0
        ):
            missing.append(name)

    report["missing_files"] = missing

    if missing:
        report["status"] = "incomplete"
    elif report["age_hours"] < 0:
        report["status"] = "future_timestamp"
    elif report["age_hours"] > 36:
        report["status"] = "overdue"
    else:
        report["status"] = "files_present"

    return report


def collect_operations(*, now=None):
    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() is None or now.utcoffset().total_seconds() != 0:
        raise ValueError("Operations time must be UTC")

    automation = {}

    for name in COMPONENTS:
        automation[name] = {
            "timer": inspect_unit(
                f"infrastructure-{name}.timer"
            ),
            "service": inspect_unit(
                f"infrastructure-{name}.service"
            ),
        }

    backups = {}

    for name, (directory, prefix, required) in BACKUP_TYPES.items():
        try:
            backups[name] = inspect_backup(
                BACKUP_ROOT / directory,
                prefix,
                required,
                now=now,
            )

        except OSError:
            backups[name] = {
                "status": "inspection_failed",
                "latest_bundle": None,
                "bundle_count": None,
                "age_hours": None,
                "independently_reverified": False,
            }

    usage = shutil.disk_usage(PROJECT_ROOT / "data")

    return {
        "operations_dashboard_version": 1,
        "generated_at_utc": now.isoformat(),
        "automation": automation,
        "backups": backups,
        "storage": {
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "minimum_free_bytes": 4 * 1024**3,
            "above_reserve_bytes": max(
                0, usage.free - 4 * 1024**3
            ),
        },
    }


def unit_property(unit, field):
    if not unit["available"]:
        return "Unavailable"

    return unit["properties"].get(field) or "Not reported"


def render_operations(report):
    def gib(value):
        return f"{value / 1024**3:.2f} GiB"

    timer_rows = []
    service_rows = []

    for name, component in report["automation"].items():
        timer = component["timer"]
        service = component["service"]

        timer_rows.append((
            name.title(),
            unit_property(timer, "ActiveState"),
            unit_property(timer, "UnitFileState"),
            unit_property(timer, "LastTriggerUSec"),
            unit_property(timer, "NextElapseUSecRealtime"),
        ))

        service_rows.append((
            name.title(),
            unit_property(service, "ActiveState"),
            unit_property(service, "Result"),
            unit_property(service, "ExecMainStatus"),
            unit_property(service, "ExecMainExitTimestamp"),
        ))

    timers = table(
        ("Timer", "State", "Enabled", "Last trigger", "Next trigger"),
        timer_rows,
    )

    services = table(
        ("Service", "State", "Result", "Exit code", "Last exit"),
        service_rows,
    )

    backup_rows = []

    for name, item in report["backups"].items():
        age = item["age_hours"]

        backup_rows.append((
            name.title(),
            item["status"].replace("_", " "),
            item["bundle_count"],
            "Unavailable" if age is None else f"{age:.2f} h",
            item["latest_bundle"] or "Unavailable",
        ))

    backups = table(
        ("Database", "Inventory status", "Bundles", "Age", "Latest bundle"),
        backup_rows,
    )

    storage = report["storage"]

    cards = "".join(
        '<div class="card">'
        f'<div>{escape(label)}</div>'
        f'<strong>{gib(value)}</strong>'
        '</div>'
        for label, value in (
            ("Filesystem capacity", storage["total_bytes"]),
            ("Available space", storage["free_bytes"]),
            ("Safety reserve", storage["minimum_free_bytes"]),
            ("Available above reserve", storage["above_reserve_bytes"]),
        )
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Infrastructure Intelligence | Operations</title>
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
.panel, .card {{
    background: #19222e;
    border: 1px solid #303d4d;
    border-radius: 8px;
    padding: 18px;
    margin: 16px 0;
}}
.grid {{
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(210px, 1fr));
    gap: 12px;
}}
.card strong {{
    display: block;
    font-size: 26px;
    margin-top: 8px;
}}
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
{render_navigation("operations")}

<h1>Infrastructure operations</h1>

<p class="muted">
Generated: {escape(report["generated_at_utc"])}
</p>

<h2>Storage capacity</h2>
<div class="grid">{cards}</div>

<section class="panel">
<h2>Scheduled automation</h2>
{timers}
<p class="muted">
Systemd timestamps are displayed in the Pi's local timezone.
</p>
</section>

<section class="panel">
<h2>Latest service execution</h2>
{services}
<p class="muted">
Inactive is normal for completed oneshot services.
A successful result should be interpreted with its exit timestamp.
</p>
</section>

<section class="panel">
<h2>Database backup inventory</h2>
{backups}
<p class="muted">
Backup age uses the UTC bundle timestamp.
Bundles older than 36 hours are marked overdue.
File presence does not independently establish backup integrity.
Off-device backup freshness is not monitored.
</p>
</section>

<a href="/api/operations">View JSON data</a>
<p class="muted">Read-only monitoring. Refreshes every 60 seconds.</p>

</body>
</html>"""
