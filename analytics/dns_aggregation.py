"""Mergeable hourly and daily DNS performance statistics."""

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
from database.storage import DEFAULT_DB


PROBES = ("local_dns", "external_dns")


def empty_probe():
    return {
        "outcomes": dict.fromkeys(
            ("ok", "failed", "unknown", "collector_failed"), 0
        ),
        "stale_signals": dict.fromkeys(
            ("true", "false", "unknown"), 0
        ),
        "response_codes": {},
        "latency_ms": empty_moments(),
    }


def finalize_probe(state):
    outcomes = state["outcomes"]
    stale = state["stale_signals"]

    observations = sum(outcomes.values())
    known = outcomes["ok"] + outcomes["failed"]
    known_stale = stale["true"] + stale["false"]

    return {
        **state,
        "observations": observations,
        "success_rate_percent": (
            outcomes["ok"] * 100 / known
            if known else None
        ),
        "known_outcome_coverage_percent": (
            known * 100 / observations
            if observations else None
        ),
        "stale_signal_rate_percent": (
            stale["true"] * 100 / known_stale
            if known_stale else None
        ),
        "latency_ms": finalize_moments(
            state["latency_ms"]
        ),
    }


def summarize_probe(records, name):
    state = empty_probe()
    codes = Counter()

    for row in records:
        if row["collector_status"] != "collected":
            state["outcomes"]["collector_failed"] += 1
            continue

        probe = row["data"][name]
        outcome = probe["status"]

        state["outcomes"][outcome] += 1

        if probe["response_code"] is not None:
            codes[probe["response_code"]] += 1

        if outcome != "ok":
            continue

        update_moments(
            state["latency_ms"],
            probe["query_time_ms"],
        )

        stale = probe["stale_answer"]

        if stale is True:
            state["stale_signals"]["true"] += 1
        elif stale is False:
            state["stale_signals"]["false"] += 1
        else:
            state["stale_signals"]["unknown"] += 1

    state["response_codes"] = dict(codes)

    return finalize_probe(state)


def merge_probes(first, second):
    result = empty_probe()

    for field in (
        "outcomes",
        "stale_signals",
        "response_codes",
    ):
        counts = Counter(first[field])
        counts.update(second[field])
        result[field] = dict(counts)

    result["latency_ms"] = merge_moments(
        first["latency_ms"],
        second["latency_ms"],
    )

    return finalize_probe(result)


def summarize_dns_records(records):
    return {
        "snapshots": len(records),
        "probes": {
            name: summarize_probe(records, name)
            for name in PROBES
        },
    }


def summarize_hourly_dns(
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
        "network",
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
            minute=0, second=0, microsecond=0
        )

        groups[hour].append(row)

    return {
        "aggregation": "hourly_dns",
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": history["count"],
        "buckets": [
            {
                "start_utc": hour.isoformat(),
                "end_utc": (
                    hour + timedelta(hours=1)
                ).isoformat(),
                **summarize_dns_records(records),
            }
            for hour, records in groups.items()
        ],
    }


def rollup_dns(buckets):
    result = summarize_dns_records([])
    populated = 0

    for bucket in buckets:
        result["snapshots"] += bucket["snapshots"]

        if bucket["snapshots"]:
            populated += 1

        for name in PROBES:
            result["probes"][name] = merge_probes(
                result["probes"][name],
                bucket["probes"][name],
            )

    return {
        **result,
        "hours_included": len(buckets),
        "hours_with_snapshots": populated,
        "hours_without_snapshots": len(buckets) - populated,
    }


def summarize_daily_dns(
    *,
    day,
    hostname=None,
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

    hourly = summarize_hourly_dns(
        db_path=db_path,
        hostname=hostname,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    summary = rollup_dns(hourly["buckets"])

    return {
        "aggregation": "daily_dns",
        "hostname": hourly["hostname"],
        "date_utc": selected.isoformat(),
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

    parser.add_argument("--hostname")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--date")
    parser.add_argument("--start")
    parser.add_argument("--end")

    args = parser.parse_args()

    options = {
        "hostname": args.hostname,
        "db_path": args.db,
    }

    if args.date and not (args.start or args.end):
        report = summarize_daily_dns(
            day=args.date, **options
        )

    elif args.start and args.end and not args.date:
        report = summarize_hourly_dns(
            start=args.start,
            end=args.end,
            **options,
        )

    else:
        parser.error("Specify --date OR both --start and --end")

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
