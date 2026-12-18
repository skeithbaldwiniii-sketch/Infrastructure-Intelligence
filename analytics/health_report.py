"""Unified read-only infrastructure health reporting."""

import socket
import argparse
import json

from datetime import datetime, timedelta, UTC

from analytics.history import query_history
from analytics.incident_context import (
    align_collectors,
    summarize_context,
)
from analytics.connectivity import analyze_connectivity
from analytics.incident_triage import analyze_triage
from analytics.host_diagnostics import analyze_host_health


def utc_timestamp(value):
    timestamp = datetime.fromisoformat(value)

    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must be UTC")

    return timestamp


def build_health_report(
    system,
    hardware,
    network,
    *,
    hostname,
    start,
    end,
):
    first = utc_timestamp(start)
    last = utc_timestamp(end)

    if first >= last:
        raise ValueError("Invalid reporting window")

    system = list(system)
    hardware = list(hardware)
    network = list(network)

    aligned = align_collectors(system, hardware, network)

    timestamps = []

    for record in network:
        timestamp = utc_timestamp(
            record["started_at_utc"]
        )

        if not first <= timestamp < last:
            raise ValueError("Observation outside reporting window")

        if record["hostname"] != hostname:
            raise ValueError("Unexpected hostname")

        timestamps.append(timestamp)

    triage = analyze_triage(network, max_groups=0)
    connectivity = analyze_connectivity(network)

    host = analyze_host_health(
        hardware,
        max_events=0,
    )

    context = summarize_context(aligned)

    resources = {
        field: context["metrics"][field]
        for field in (
            "cpu_percent",
            "memory_percent",
            "disk_percent",
            "swap_percent",
            "snapshot_duration_seconds",
        )
    }

    leading_gap = (
        (timestamps[0] - first).total_seconds()
        if timestamps else None
    )

    trailing_gap = (
        (last - timestamps[-1]).total_seconds()
        if timestamps else None
    )

    coverage_warning = (
        not timestamps
        or triage["collection_gaps"] > 0
        or leading_gap > 90
        or trailing_gap > 90
    )

    collector_unavailable = any(
        status != "collected"
        for outcomes in context[
            "collector_outcomes"
        ].values()
        for status in outcomes
    )

    missing_resources = any(
        metric["missing"] > 0
        for metric in resources.values()
    )

    priorities = triage["groups_by_priority"]

    if not aligned:
        assessment = "no_data"
    elif priorities["attention"]:
        assessment = "attention"
    elif (
        priorities["review"]
        or host["affected_snapshots"]
        or collector_unavailable
        or missing_resources
    ):
        assessment = "review"
    elif priorities["watch"] or coverage_warning:
        assessment = "watch"
    elif priorities["informational"]:
        assessment = "informational"
    else:
        assessment = "no_flags_detected"

    return {
        "health_report_version": 1,
        "hostname": hostname,
        "assessment": assessment,
        "policy": "exploratory",
        "window": {
            "start_utc": first.isoformat(),
            "end_utc": last.isoformat(),
            "observations": len(aligned),
            "collector_records": len(aligned) * 3,
            "first_observation_utc": (
                timestamps[0].isoformat()
                if timestamps else None
            ),
            "last_observation_utc": (
                timestamps[-1].isoformat()
                if timestamps else None
            ),
            "collection_gaps": triage["collection_gaps"],
            "leading_gap_seconds": leading_gap,
            "trailing_gap_seconds": trailing_gap,
            "coverage_warning": coverage_warning,
        },
        "collector_outcomes": context["collector_outcomes"],
        "resources": resources,
        "hardware": {
            "temperature_c": host["temperature_c"],
            "current_throttle_flags": (
                host["current_throttle_flags"]
            ),
            "historical_throttle_flags": (
                host["historical_throttle_flags"]
            ),
            "affected_snapshots": host["affected_snapshots"],
            "signals": host["signal_counts"],
        },
        "services": host["services"],
        "connectivity": {
            name: {
                "success_rate_percent": (
                    probe["success_rate_percent"]
                ),
                "known_outcome_coverage_percent": (
                    probe["known_outcome_coverage_percent"]
                ),
                "outcomes": probe["outcomes"],
                "slow_observations": probe["slow_observations"],
                "median_ms": probe["latency_ms"]["median"],
                "p95_ms": probe["latency_ms"]["p95"],
                "p99_ms": probe["latency_ms"]["p99"],
                "maximum_ms": probe["latency_ms"]["maximum"],
            }
            for name, probe in connectivity["probes"].items()
        },
        "incidents": {
            "network_affected_snapshots": (
                triage["affected_snapshots"]
            ),
            "individual_probe_episodes": (
                triage["individual_probe_episodes"]
            ),
            "incident_groups": triage["incident_groups"],
            "groups_by_priority": priorities,
        },
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--limit", type=int, default=10000)

    args = parser.parse_args()

    now = datetime.now(UTC)

    if args.start is None and args.end is None:
        end = now.replace(
            second=0,
            microsecond=0,
        ) - timedelta(minutes=2)

        start = end - timedelta(hours=1)

    elif args.start is not None and args.end is not None:
        start = utc_timestamp(args.start)
        end = utc_timestamp(args.end)

    else:
        parser.error("Supply both --start and --end")

    if start >= end or end > now:
        parser.error("Reporting window must be closed and valid")

    histories = {}

    for collector in ("system", "host_health", "network"):
        report = query_history(
            collector,
            hostname=args.hostname,
            start=start.isoformat(),
            end=end.isoformat(),
            limit=args.limit,
        )

        if report["truncated"]:
            raise RuntimeError(
                f"Incomplete history: {collector}"
            )

        histories[collector] = report["records"]

    report = build_health_report(
        histories["system"],
        histories["host_health"],
        histories["network"],
        hostname=args.hostname,
        start=start.isoformat(),
        end=end.isoformat(),
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
