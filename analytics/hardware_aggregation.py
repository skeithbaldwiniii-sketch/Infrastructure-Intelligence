"""Hourly hardware health and service-state aggregation."""

import argparse
import json
import socket

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from analytics.aggregation import (
    empty_moments,
    update_moments,
    finalize_moments,
    hour_boundary,
)
from analytics.availability import (
    EXPECTED_STATES,
    summarize_service,
)
from analytics.history import query_history
from database.storage import DEFAULT_DB


THROTTLE_FLAGS = (
    "undervoltage_now",
    "frequency_capped_now",
    "throttled_now",
    "soft_temperature_limit_now",
    "undervoltage_occurred",
    "frequency_capping_occurred",
    "throttling_occurred",
    "soft_temperature_limit_occurred",
)


def summarize_hardware(records):
    temperature = empty_moments()
    errors = Counter()
    failures = 0

    flags = {
        name: {"true": 0, "false": 0, "unknown": 0}
        for name in THROTTLE_FLAGS
    }

    for row in records:
        if row["collector_status"] != "collected":
            failures += 1
            update_moments(temperature, None)

            for counts in flags.values():
                counts["unknown"] += 1

            continue

        hardware = row["data"]["hardware"]

        update_moments(
            temperature, hardware["temperature_c"]
        )

        errors.update(hardware["errors"].keys())

        observed = hardware["throttle_flags"] or {}

        for name, counts in flags.items():
            value = observed.get(name)

            if value is True:
                counts["true"] += 1
            elif value is False:
                counts["false"] += 1
            else:
                counts["unknown"] += 1

    return {
        "snapshots": len(records),
        "host_health_collector_failures": failures,
        "temperature_c": finalize_moments(temperature),
        "hardware_errors": dict(errors),
        "throttle_flag_observations": flags,
        "services": {
            name: summarize_service(records, name, expected)
            for name, expected in EXPECTED_STATES.items()
        },
    }


def summarize_hourly_hardware(
    *,
    start,
    end,
    hostname=None,
    db_path=DEFAULT_DB,
):
    hostname = (
        hostname if hostname is not None
        else socket.gethostname()
    )

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Hostname must be nonempty")

    first = hour_boundary(start)
    last = hour_boundary(end)

    if not timedelta(0) < last - first <= timedelta(hours=24):
        raise ValueError("Invalid aggregation window")

    history = query_history(
        "host_health",
        db_path=db_path,
        hostname=hostname,
        start=first.isoformat(),
        end=last.isoformat(),
        limit=10000,
    )

    if history["truncated"]:
        raise RuntimeError("Aggregation input was truncated")

    groups = {}
    cursor = first

    while cursor < last:
        groups[cursor] = []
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

        groups[hour].append(row)

    buckets = [
        {
            "start_utc": hour.isoformat(),
            "end_utc": (
                hour + timedelta(hours=1)
            ).isoformat(),
            **summarize_hardware(records),
        }
        for hour, records in groups.items()
    ]

    return {
        "aggregation": "hourly_hardware",
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": history["count"],
        "buckets": buckets,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--hostname")
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)

    args = parser.parse_args()

    report = summarize_hourly_hardware(
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
