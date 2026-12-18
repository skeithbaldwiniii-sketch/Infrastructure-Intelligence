"""Daily rollups of hardware health and service observations."""

import argparse
import json

from collections import Counter
from datetime import date, datetime, time, timedelta, UTC
from pathlib import Path

from analytics.aggregation import (
    merge_moments,
    finalize_moments,
)
from analytics.availability import EXPECTED_STATES
from analytics.hardware_aggregation import (
    summarize_hardware,
    summarize_hourly_hardware,
)
from database.storage import DEFAULT_DB


def merge_service(first, second):
    """Merge service observations under the same policy."""

    if first["expected_state"] != second["expected_state"]:
        raise ValueError("Service expectation mismatch")

    outcomes = Counter(first["outcomes"])
    outcomes.update(second["outcomes"])

    active_states = Counter(first["observed_active_states"])
    active_states.update(second["observed_active_states"])

    load_states = Counter(first["observed_load_states"])
    load_states.update(second["observed_load_states"])

    observations = (
        first["observations"] + second["observations"]
    )

    known = outcomes["expected"] + outcomes["unexpected"]

    return {
        "expected_state": first["expected_state"],
        "observations": observations,
        "outcomes": dict(outcomes),
        "observed_active_states": dict(active_states),
        "observed_load_states": dict(load_states),
        "expected_state_rate_percent": (
            outcomes["expected"] * 100 / known
            if known else None
        ),
        "known_outcome_coverage_percent": (
            known * 100 / observations
            if observations else None
        ),
        "latest_outcome": (
            second["latest_outcome"]
            if second["latest_outcome"] is not None
            else first["latest_outcome"]
        ),
    }


def rollup_hardware(buckets):
    """Combine chronologically ordered hourly summaries."""

    result = summarize_hardware([])
    errors = Counter()

    populated_hours = 0

    for bucket in buckets:
        result["snapshots"] += bucket["snapshots"]

        if bucket["snapshots"]:
            populated_hours += 1

        result["host_health_collector_failures"] += (
            bucket["host_health_collector_failures"]
        )

        result["temperature_c"] = merge_moments(
            result["temperature_c"],
            bucket["temperature_c"],
        )

        errors.update(bucket["hardware_errors"])

        for name, counts in result[
            "throttle_flag_observations"
        ].items():
            for outcome in counts:
                counts[outcome] += bucket[
                    "throttle_flag_observations"
                ][name][outcome]

        for service in EXPECTED_STATES:
            result["services"][service] = merge_service(
                result["services"][service],
                bucket["services"][service],
            )

    result["temperature_c"] = finalize_moments(
        result["temperature_c"]
    )

    result["hardware_errors"] = dict(errors)

    return {
        **result,
        "hours_included": len(buckets),
        "hours_with_snapshots": populated_hours,
        "hours_without_snapshots": (
            len(buckets) - populated_hours
        ),
    }


def summarize_daily_hardware(
    *,
    day,
    hostname=None,
    db_path=DEFAULT_DB,
    now=None,
):
    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    selected_day = date.fromisoformat(day)

    start = datetime.combine(
        selected_day, time.min, tzinfo=UTC
    )

    day_end = start + timedelta(days=1)

    completed_hour = now.replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    end = min(day_end, completed_hour)

    if end <= start:
        raise ValueError(
            "Selected day has no completed hours"
        )

    hourly = summarize_hourly_hardware(
        db_path=db_path,
        hostname=hostname,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    summary = rollup_hardware(hourly["buckets"])

    return {
        "aggregation": "daily_hardware",
        "hostname": hourly["hostname"],
        "date_utc": selected_day.isoformat(),
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "calendar_day_end_utc": day_end.isoformat(),
        "calendar_day_closed": now >= day_end,
        "hours_not_yet_included": (
            24 - summary["hours_included"]
        ),
        **summary,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--date", required=True)
    parser.add_argument("--hostname")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)

    args = parser.parse_args()

    report = summarize_daily_hardware(
        day=args.date,
        hostname=args.hostname,
        db_path=args.db,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
