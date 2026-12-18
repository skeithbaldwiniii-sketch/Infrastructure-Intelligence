"""Mergeable hourly and daily network traffic aggregation."""

import argparse
import json
import socket

from collections import Counter
from datetime import date, datetime, time, timedelta, UTC
from pathlib import Path

from analytics.aggregation import (
    empty_moments,
    update_moments,
    merge_moments,
    finalize_moments,
    hour_boundary,
)
from analytics.history import query_history
from analytics.network import calculate_intervals
from database.storage import DEFAULT_DB


def empty_bucket():
    return {
        "snapshots": 0,
        "unpaired_snapshots": 0,
        "intervals": 0,
        "valid_intervals": 0,
        "excluded_intervals": 0,
        "interval_statuses": {},
        "received_bytes": 0,
        "sent_bytes": 0,
        "observed_seconds": 0.0,
        "download_bps": empty_moments(),
        "upload_bps": empty_moments(),
    }


def add_interval(bucket, interval):
    status = interval["status"]

    bucket["intervals"] += 1

    counts = bucket["interval_statuses"]
    counts[status] = counts.get(status, 0) + 1

    if status != "valid":
        bucket["excluded_intervals"] += 1
        return

    bucket["valid_intervals"] += 1

    bucket["received_bytes"] += interval["received_bytes"]
    bucket["sent_bytes"] += interval["sent_bytes"]
    bucket["observed_seconds"] += interval["elapsed_seconds"]

    update_moments(
        bucket["download_bps"],
        interval["download_bps"],
    )

    update_moments(
        bucket["upload_bps"],
        interval["upload_bps"],
    )


def finalize_bucket(bucket):
    seconds = bucket["observed_seconds"]

    return {
        **bucket,
        "weighted_download_bps": (
            bucket["received_bytes"] * 8 / seconds
            if seconds else None
        ),
        "weighted_upload_bps": (
            bucket["sent_bytes"] * 8 / seconds
            if seconds else None
        ),
        "download_bps": finalize_moments(
            bucket["download_bps"]
        ),
        "upload_bps": finalize_moments(
            bucket["upload_bps"]
        ),
    }


def bucket_hour(row):
    return datetime.fromisoformat(
        row["started_at_utc"]
    ).replace(
        minute=0,
        second=0,
        microsecond=0,
    )


def aggregate_records(
    records,
    *,
    first,
    last,
    interface,
    previous=None,
):
    groups = {}
    cursor = first

    while cursor < last:
        groups[cursor] = empty_bucket()
        cursor += timedelta(hours=1)

    for row in records:
        groups[bucket_hour(row)]["snapshots"] += 1

    sequence = (
        [previous] + records
        if previous is not None else records
    )

    if records and previous is None:
        groups[bucket_hour(records[0])][
            "unpaired_snapshots"
        ] += 1

    intervals = calculate_intervals(sequence, interface)

    if len(intervals) != max(0, len(sequence) - 1):
        raise RuntimeError("Unexpected interval count")

    for row, interval in zip(sequence[1:], intervals):
        add_interval(groups[bucket_hour(row)], interval)

    return [
        {
            "start_utc": hour.isoformat(),
            "end_utc": (
                hour + timedelta(hours=1)
            ).isoformat(),
            **finalize_bucket(bucket),
        }
        for hour, bucket in groups.items()
    ]


def summarize_hourly_network(
    *,
    start,
    end,
    hostname=None,
    interface="wlan0",
    db_path=DEFAULT_DB,
):
    hostname = (
        hostname if hostname is not None
        else socket.gethostname()
    )

    for value in (hostname, interface):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                "Hostname and interface must be nonempty"
            )

    first = hour_boundary(start)
    last = hour_boundary(end)

    if not timedelta(0) < last - first <= timedelta(hours=24):
        raise ValueError("Invalid aggregation window")

    history = query_history(
        "network",
        db_path=db_path,
        hostname=hostname,
        start=first.isoformat(),
        end=last.isoformat(),
        limit=10000,
    )

    if history["truncated"]:
        raise RuntimeError("Aggregation input was truncated")

    preceding = query_history(
        "network",
        db_path=db_path,
        hostname=hostname,
        end=first.isoformat(),
        limit=1,
    )

    previous = (
        preceding["records"][-1]
        if preceding["records"] else None
    )

    buckets = aggregate_records(
        history["records"],
        first=first,
        last=last,
        interface=interface,
        previous=previous,
    )

    return {
        "aggregation": "hourly_network",
        "hostname": hostname,
        "interface": interface,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": history["count"],
        "preceding_snapshot_available": previous is not None,
        "interval_attribution": "ending_snapshot_hour",
        "buckets": buckets,
    }


def rollup_network(buckets):
    result = empty_bucket()

    additive = (
        "snapshots",
        "unpaired_snapshots",
        "intervals",
        "valid_intervals",
        "excluded_intervals",
        "received_bytes",
        "sent_bytes",
        "observed_seconds",
    )

    statuses = Counter()
    populated = 0

    for bucket in buckets:
        if bucket["snapshots"]:
            populated += 1

        for field in additive:
            result[field] += bucket[field]

        statuses.update(bucket["interval_statuses"])

        for metric in ("download_bps", "upload_bps"):
            result[metric] = merge_moments(
                result[metric],
                bucket[metric],
            )

    result["interval_statuses"] = dict(statuses)

    return {
        **finalize_bucket(result),
        "hours_included": len(buckets),
        "hours_with_snapshots": populated,
        "hours_without_snapshots": len(buckets) - populated,
    }


def summarize_daily_network(
    *,
    day,
    hostname=None,
    interface="wlan0",
    db_path=DEFAULT_DB,
    now=None,
):
    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    selected = date.fromisoformat(day)

    start = datetime.combine(
        selected, time.min, tzinfo=UTC
    )

    day_end = start + timedelta(days=1)

    completed_hour = now.replace(
        minute=0, second=0, microsecond=0
    )

    end = min(day_end, completed_hour)

    if end <= start:
        raise ValueError("Selected day has no completed hours")

    hourly = summarize_hourly_network(
        db_path=db_path,
        hostname=hostname,
        interface=interface,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    summary = rollup_network(hourly["buckets"])

    return {
        "aggregation": "daily_network",
        "hostname": hourly["hostname"],
        "interface": hourly["interface"],
        "date_utc": selected.isoformat(),
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "calendar_day_end_utc": day_end.isoformat(),
        "calendar_day_closed": now >= day_end,
        "hours_not_yet_included": (
            24 - summary["hours_included"]
        ),
        "interval_attribution": "ending_snapshot_hour",
        **summary,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname")
    parser.add_argument("--interface", default="wlan0")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--date")
    parser.add_argument("--start")
    parser.add_argument("--end")

    args = parser.parse_args()

    options = {
        "hostname": args.hostname,
        "interface": args.interface,
        "db_path": args.db,
    }

    if args.date and not (args.start or args.end):
        report = summarize_daily_network(
            day=args.date, **options
        )

    elif args.start and args.end and not args.date:
        report = summarize_hourly_network(
            start=args.start,
            end=args.end,
            **options,
        )

    else:
        parser.error("Specify --date OR both --start and --end")

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
