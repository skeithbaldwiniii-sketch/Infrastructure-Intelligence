"""Cross-system context for infrastructure incidents."""

import socket
import argparse
import json
import math

from collections import Counter
from datetime import datetime

from analytics.history import query_history
from analytics.incidents import classify_observation
from analytics.incident_triage import analyze_triage
from analytics.robust import describe_robust


SYSTEM_METRICS = (
    "cpu_percent",
    "memory_percent",
    "disk_percent",
    "swap_percent",
)


def index_records(records):
    indexed = {}

    for record in records:
        identity = record["snapshot_id"]

        if identity in indexed:
            raise RuntimeError("Duplicate snapshot identity")

        indexed[identity] = record

    return indexed


def align_collectors(system, hardware, network):
    """Join collector observations using exact snapshot identities."""

    indexed = {
        "system": index_records(system),
        "hardware": index_records(hardware),
        "network": index_records(network),
    }

    identities = set(indexed["network"])

    for name, records in indexed.items():
        if set(records) != identities:
            raise RuntimeError(
                f"Collector snapshot alignment failed: {name}"
            )

    aligned = []

    for record in network:
        identity = record["snapshot_id"]

        joined = {
            name: records[identity]
            for name, records in indexed.items()
        }

        for name, item in joined.items():
            for field in ("hostname", "started_at_utc"):
                if item[field] != record[field]:
                    raise RuntimeError(
                        f"Snapshot metadata mismatch: {name}"
                    )

        aligned.append(joined)

    return aligned


def numeric_value(value):
    if (
        type(value) in (int, float)
        and math.isfinite(value)
    ):
        return value

    return None


def system_value(record, field):
    if record.get("collector_status") != "collected":
        return None

    data = record.get("data")

    if not isinstance(data, dict):
        return None

    return numeric_value(data.get(field))


def compact_statistics(values):
    result = describe_robust(values)

    return {
        key: result[key]
        for key in (
            "count",
            "missing",
            "mean",
            "median",
            "p95",
            "maximum",
        )
    }


def summarize_context(rows):
    metrics = {
        field: compact_statistics([
            system_value(row["system"], field)
            for row in rows
        ])
        for field in SYSTEM_METRICS
    }

    metrics["snapshot_duration_seconds"] = (
        compact_statistics([
            numeric_value(
                row["network"].get("snapshot_duration")
            )
            for row in rows
        ])
    )

    for name in ("system", "hardware", "network"):
        metrics[f"{name}_collector_duration_seconds"] = (
            compact_statistics([
                numeric_value(
                    row[name].get("collector_duration")
                )
                for row in rows
            ])
        )

    return {
        "snapshots": len(rows),
        "collector_outcomes": {
            name: dict(Counter(
                row[name].get("collector_status", "unknown")
                for row in rows
            ))
            for name in ("system", "hardware", "network")
        },
        "metrics": metrics,
    }


def observation_context(row):
    network = row["network"]

    return {
        "snapshot_id": network["snapshot_id"],
        "started_at_utc": network["started_at_utc"],
        "snapshot_status": network.get("snapshot_status"),
        "signals": [
            {
                "probe": probe,
                "event_type": event,
                "latency_ms": value,
            }
            for (probe, event), value
            in classify_observation(network).items()
        ],
        "system": {
            field: system_value(row["system"], field)
            for field in SYSTEM_METRICS
        },
        "collector_statuses": {
            name: record.get("collector_status")
            for name, record in row.items()
        },
        "host_health": row["hardware"].get("data"),
        "snapshot_duration_seconds": network.get(
            "snapshot_duration"
        ),
    }


def analyze_context(
    system,
    hardware,
    network,
    *,
    max_groups=5,
    max_context_per_group=3,
):
    if (
        type(max_context_per_group) is not int
        or max_context_per_group < 0
    ):
        raise ValueError("Invalid context limit")

    system = list(system)
    hardware = list(hardware)
    network = list(network)

    aligned = align_collectors(
        system, hardware, network
    )

    triage = analyze_triage(
        network,
        max_groups=max_groups,
    )

    affected = []
    unaffected = []

    for row in aligned:
        if classify_observation(row["network"]):
            affected.append(row)
        else:
            unaffected.append(row)

    if len(affected) != triage["affected_snapshots"]:
        raise RuntimeError("Incident context count mismatch")

    enriched = []

    for group in triage["groups"]:
        first = datetime.fromisoformat(
            group["first_observed_utc"]
        )

        last = datetime.fromisoformat(
            group["last_observed_utc"]
        )

        selected = [
            row for row in affected
            if first <= datetime.fromisoformat(
                row["network"]["started_at_utc"]
            ) <= last
        ]

        if len(selected) != group["affected_snapshots"]:
            raise RuntimeError("Group context count mismatch")

        enriched.append({
            **group,
            "context_observations": len(selected),
            "context_displayed": min(
                len(selected), max_context_per_group
            ),
            "context": [
                observation_context(row)
                for row in selected[:max_context_per_group]
            ],
        })

    return {
        "context_version": 1,
        "policy": "exploratory",
        "alignment": "exact_snapshot_id",
        "aligned_snapshots": len(aligned),
        "affected": summarize_context(affected),
        "unaffected": summarize_context(unaffected),
        "incident_groups": triage["incident_groups"],
        "groups_by_priority": triage["groups_by_priority"],
        "groups_displayed": len(enriched),
        "groups": enriched,
        "causal_attribution": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--max-groups", type=int, default=5)

    args = parser.parse_args()

    histories = {}

    for collector in ("system", "host_health", "network"):
        report = query_history(
            collector,
            hostname=args.hostname,
            start=args.start,
            end=args.end,
            limit=args.limit,
        )

        if report["truncated"]:
            raise RuntimeError(
                f"Incomplete history: {collector}"
            )

        histories[collector] = report["records"]

    result = analyze_context(
        histories["system"],
        histories["host_health"],
        histories["network"],
        max_groups=args.max_groups,
    )

    result.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
