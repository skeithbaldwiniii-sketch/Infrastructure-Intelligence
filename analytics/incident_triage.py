"""Consolidate connectivity signals into prioritized incident groups."""

import socket
import argparse
import json

from collections import Counter
from datetime import datetime

from analytics.history import query_history
from analytics.incidents import (
    analyze_incidents,
    classify_observation,
)


PRIORITIES = {
    "informational": 0,
    "watch": 1,
    "review": 2,
    "attention": 3,
}


def summarize_group(records, closing_reason, max_gap_seconds):
    report = analyze_incidents(
        records,
        max_gap_seconds=max_gap_seconds,
        max_incidents=len(records) * 10,
    )

    episodes = report["episodes"]

    affected_probes = sorted({
        event["probe"] for event in episodes
    })

    non_latency = [
        event for event in episodes
        if event["event_type"] != "elevated_latency"
    ]

    sustained = any(
        event["observations"] >= 3
        for event in non_latency
    )

    if sustained:
        priority = "attention"
    elif non_latency:
        priority = "review"
    elif len(records) > 1 or len(affected_probes) > 1:
        priority = "watch"
    else:
        priority = "informational"

    first = datetime.fromisoformat(
        records[0]["started_at_utc"]
    )

    last = datetime.fromisoformat(
        records[-1]["started_at_utc"]
    )

    return {
        "priority": priority,
        "first_observed_utc": first.isoformat(),
        "last_observed_utc": last.isoformat(),
        "observed_span_seconds": (
            last - first
        ).total_seconds(),
        "affected_snapshots": len(records),
        "affected_probes": affected_probes,
        "probe_episodes": report["total_episodes"],
        "closing_reason": closing_reason,
        "episodes": episodes,
    }


def analyze_triage(
    records,
    *,
    max_gap_seconds=90,
    max_groups=20,
):
    if type(max_groups) is not int or max_groups < 0:
        raise ValueError("Invalid incident group limit")

    records = list(records)

    # Reuse chronology and timestamp validation.
    original = analyze_incidents(
        records,
        max_gap_seconds=max_gap_seconds,
        max_incidents=0,
    )

    groups = []
    active = []
    previous = None

    def close_group(reason):
        if active:
            groups.append(
                summarize_group(
                    active,
                    reason,
                    max_gap_seconds,
                )
            )
            active.clear()

    for record in records:
        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        if previous is not None:
            elapsed = (
                timestamp - previous
            ).total_seconds()

            if elapsed > max_gap_seconds:
                close_group("collection_gap")

        signals = classify_observation(record)

        if signals:
            active.append(record)
        else:
            close_group("normal_observation")

        previous = timestamp

    close_group("window_end")

    grouped_snapshots = sum(
        group["affected_snapshots"]
        for group in groups
    )

    grouped_episodes = sum(
        group["probe_episodes"]
        for group in groups
    )

    if grouped_snapshots != original["affected_snapshots"]:
        raise RuntimeError("Incident snapshot count mismatch")

    if grouped_episodes != original["total_episodes"]:
        raise RuntimeError("Incident episode count mismatch")

    groups.sort(
        key=lambda group: (
            -PRIORITIES[group["priority"]],
            group["first_observed_utc"],
        )
    )

    counts = Counter(
        group["priority"] for group in groups
    )

    return {
        "triage_version": 1,
        "policy": "exploratory",
        "source_snapshots": len(records),
        "affected_snapshots": grouped_snapshots,
        "collection_gaps": original["collection_gaps"],
        "individual_probe_episodes": grouped_episodes,
        "incident_groups": len(groups),
        "groups_by_priority": {
            name: counts[name]
            for name in PRIORITIES
        },
        "groups_displayed": min(max_groups, len(groups)),
        "display_order": "priority_then_chronological",
        "groups": groups[:max_groups],
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--max-groups", type=int, default=20)

    args = parser.parse_args()

    history = query_history(
        "network",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete triage history")

    report = analyze_triage(
        history["records"],
        max_groups=args.max_groups,
    )

    report.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
