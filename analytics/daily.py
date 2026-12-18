"""Daily rollups of mergeable hourly system statistics."""

import argparse
import json

from datetime import date, datetime, time, timedelta, UTC
from pathlib import Path

from analytics.aggregation import (
    AGGREGATED_METRICS,
    empty_moments,
    merge_moments,
    finalize_moments,
    summarize_hourly,
)
from database.storage import DEFAULT_DB


def rollup_hourly(buckets):
    """Combine hourly statistics without losing sample weights."""

    metrics = {
        name: empty_moments()
        for name in AGGREGATED_METRICS
    }

    statuses = dict.fromkeys(
        ("complete", "partial", "failed"), 0
    )

    snapshots = 0
    failures = 0
    populated_hours = 0

    for bucket in buckets:
        snapshots += bucket["snapshots"]
        failures += bucket["system_collector_failures"]

        if bucket["snapshots"]:
            populated_hours += 1

        for status in statuses:
            statuses[status] += bucket[
                "snapshot_statuses"
            ][status]

        for name in metrics:
            metrics[name] = merge_moments(
                metrics[name],
                bucket["metrics"][name],
            )

    return {
        "source_snapshots": snapshots,
        "hours_included": len(buckets),
        "hours_with_snapshots": populated_hours,
        "hours_without_snapshots": (
            len(buckets) - populated_hours
        ),
        "system_collector_failures": failures,
        "snapshot_statuses": statuses,
        "metrics": {
            name: finalize_moments(state)
            for name, state in metrics.items()
        },
    }


def summarize_daily(
    *,
    day,
    hostname=None,
    db_path=DEFAULT_DB,
    now=None,
):
    """Summarize completed UTC hours within a calendar day."""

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

    hourly = summarize_hourly(
        db_path=db_path,
        hostname=hostname,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    summary = rollup_hourly(hourly["buckets"])

    return {
        "aggregation": "daily",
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
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB
    )

    args = parser.parse_args()

    report = summarize_daily(
        day=args.date,
        hostname=args.hostname,
        db_path=args.db,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
