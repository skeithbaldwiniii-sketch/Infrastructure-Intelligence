"""Descriptive statistics for system and hardware telemetry."""

import argparse
import json
import math
import socket
import statistics

from datetime import datetime, UTC
from pathlib import Path

from analytics.history import query_history
from database.storage import DEFAULT_DB


SYSTEM_METRICS = (
    "cpu_percent",
    "memory_percent",
    "memory_used_bytes",
    "memory_available_bytes",
    "disk_percent",
    "disk_free_bytes",
    "swap_percent",
    "uptime_seconds",
)


def describe(values):
    """Summarize available samples without treating missing data as zero."""

    samples = []

    for value in values:
        if value is None:
            continue

        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("Invalid numerical measurement")

        samples.append(value)

    result = {
        "samples": len(samples),
        "missing": len(values) - len(samples),
        "minimum": None,
        "maximum": None,
        "mean": None,
        "median": None,
        "standard_deviation": None,
        "latest_available": None,
    }

    if samples:
        result.update({
            "minimum": min(samples),
            "maximum": max(samples),
            "mean": statistics.mean(samples),
            "median": statistics.median(samples),
            "standard_deviation": statistics.pstdev(samples),
            "latest_available": samples[-1],
        })

    return result


def summarize_system(
    *,
    db_path=DEFAULT_DB,
    hostname=None,
    start=None,
    end=None,
    limit=1440,
):
    """Summarize aligned system and hardware observations."""

    hostname = hostname if hostname is not None else socket.gethostname()

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Hostname must be nonempty")

    end = end if end is not None else datetime.now(UTC).isoformat()

    options = {
        "db_path": db_path,
        "hostname": hostname,
        "start": start,
        "end": end,
        "limit": limit,
    }

    system = query_history("system", **options)
    hardware = query_history("host_health", **options)

    system_rows = system["records"]
    hardware_rows = hardware["records"]

    system_ids = [row["snapshot_id"] for row in system_rows]
    hardware_ids = [row["snapshot_id"] for row in hardware_rows]

    if system_ids != hardware_ids:
        raise RuntimeError("Historical query windows are not aligned")

    metrics = {}

    for name in SYSTEM_METRICS:
        values = [
            row["data"][name]
            if row["collector_status"] == "collected"
            else None
            for row in system_rows
        ]

        metrics[name] = describe(values)

    temperatures = [
        row["data"]["hardware"]["temperature_c"]
        if row["collector_status"] == "collected"
        else None
        for row in hardware_rows
    ]

    metrics["temperature_c"] = describe(temperatures)

    return {
        "hostname": hostname,
        "start": system["start"],
        "end": system["end"],
        "snapshots": len(system_rows),
        "truncated": system["truncated"] or hardware["truncated"],
        "first_observation": (
            system_rows[0]["started_at_utc"] if system_rows else None
        ),
        "last_observation": (
            system_rows[-1]["started_at_utc"] if system_rows else None
        ),
        "system_collector_failures": sum(
            row["collector_status"] == "failed"
            for row in system_rows
        ),
        "hardware_collector_failures": sum(
            row["collector_status"] == "failed"
            for row in hardware_rows
        ),
        "metrics": metrics,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--hostname")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--limit", type=int, default=1440)

    args = parser.parse_args()

    report = summarize_system(
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
