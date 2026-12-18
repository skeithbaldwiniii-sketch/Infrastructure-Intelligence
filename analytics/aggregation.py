"""Mergeable statistics and hourly system telemetry aggregation."""

import argparse
import json
import math
import socket

from datetime import datetime, timedelta
from pathlib import Path

from analytics.history import query_history
from database.storage import DEFAULT_DB


AGGREGATED_METRICS = (
    "cpu_percent",
    "memory_percent",
    "memory_used_bytes",
    "memory_available_bytes",
    "disk_percent",
    "disk_free_bytes",
    "swap_percent",
)

MAX_WINDOW_HOURS = 24


def empty_moments():
    return {
        "count": 0,
        "missing": 0,
        "mean": None,
        "m2": 0.0,
        "minimum": None,
        "maximum": None,
    }


def update_moments(state, value):
    """Update statistical moments using Welford's algorithm."""

    if value is None:
        state["missing"] += 1
        return

    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
    ):
        raise ValueError("Invalid numerical measurement")

    state["count"] += 1
    count = state["count"]

    if count == 1:
        state["mean"] = float(value)
        state["minimum"] = value
        state["maximum"] = value
        return

    delta = value - state["mean"]
    state["mean"] += delta / count

    delta2 = value - state["mean"]
    state["m2"] += delta * delta2

    state["minimum"] = min(state["minimum"], value)
    state["maximum"] = max(state["maximum"], value)


def merge_moments(first, second):
    """Combine independent statistical summaries."""

    n1 = first["count"]
    n2 = second["count"]
    missing = first["missing"] + second["missing"]

    if not n1:
        return {**second, "missing": missing}

    if not n2:
        return {**first, "missing": missing}

    total = n1 + n2
    delta = second["mean"] - first["mean"]

    return {
        "count": total,
        "missing": missing,
        "mean": first["mean"] + delta * n2 / total,
        "m2": (
            first["m2"]
            + second["m2"]
            + delta ** 2 * n1 * n2 / total
        ),
        "minimum": min(
            first["minimum"], second["minimum"]
        ),
        "maximum": max(
            first["maximum"], second["maximum"]
        ),
    }


def finalize_moments(state):
    """Expose population variance and standard deviation."""

    count = state["count"]

    variance = (
        max(0.0, state["m2"] / count)
        if count else None
    )

    return {
        **state,
        "population_variance": variance,
        "population_standard_deviation": (
            math.sqrt(variance)
            if variance is not None else None
        ),
    }


def hour_boundary(value):
    timestamp = datetime.fromisoformat(value)

    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("Aggregation timestamps must be UTC")

    if (
        timestamp.minute
        or timestamp.second
        or timestamp.microsecond
    ):
        raise ValueError("Expected an exact hourly boundary")

    return timestamp


def new_bucket(start):
    return {
        "start_utc": start.isoformat(),
        "end_utc": (
            start + timedelta(hours=1)
        ).isoformat(),
        "snapshots": 0,
        "system_collector_failures": 0,
        "snapshot_statuses": {
            "complete": 0,
            "partial": 0,
            "failed": 0,
        },
        "metrics": {
            name: empty_moments()
            for name in AGGREGATED_METRICS
        },
    }


def summarize_hourly(
    *,
    start,
    end,
    hostname=None,
    db_path=DEFAULT_DB,
):
    """Generate read-only hourly summaries for a UTC window."""

    hostname = (
        hostname if hostname is not None
        else socket.gethostname()
    )

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Hostname must be nonempty")

    first = hour_boundary(start)
    last = hour_boundary(end)

    duration = last - first

    if not timedelta(0) < duration <= timedelta(
        hours=MAX_WINDOW_HOURS
    ):
        raise ValueError("Invalid aggregation window")

    history = query_history(
        "system",
        db_path=db_path,
        hostname=hostname,
        start=first.isoformat(),
        end=last.isoformat(),
        limit=10000,
    )

    if history["truncated"]:
        raise RuntimeError("Aggregation input was truncated")

    buckets = {}
    cursor = first

    while cursor < last:
        buckets[cursor] = new_bucket(cursor)
        cursor += timedelta(hours=1)

    for row in history["records"]:
        timestamp = datetime.fromisoformat(
            row["started_at_utc"]
        )

        hour = timestamp.replace(
            minute=0,
            second=0,
            microsecond=0,
        )

        bucket = buckets[hour]
        bucket["snapshots"] += 1

        bucket["snapshot_statuses"][
            row["snapshot_status"]
        ] += 1

        collected = row["collector_status"] == "collected"

        if not collected:
            bucket["system_collector_failures"] += 1

        for name, state in bucket["metrics"].items():
            value = row["data"][name] if collected else None
            update_moments(state, value)

    for bucket in buckets.values():
        bucket["metrics"] = {
            name: finalize_moments(state)
            for name, state in bucket["metrics"].items()
        }

    return {
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": history["count"],
        "aggregation": "hourly",
        "buckets": list(buckets.values()),
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--hostname")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)

    args = parser.parse_args()

    report = summarize_hourly(
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
