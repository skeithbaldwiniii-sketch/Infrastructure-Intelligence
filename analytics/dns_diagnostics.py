"""Robust DNS diagnostics and correlated incident observations."""

import socket
import argparse
import json
import math

from collections import Counter

from analytics.history import query_history
from analytics.robust import describe_robust


PROBES = ("local_dns", "external_dns")


def analyze_dns(records, *, slow_ms=100, max_incidents=10):
    if (
        type(slow_ms) not in (int, float)
        or not math.isfinite(slow_ms)
        or slow_ms <= 0
    ):
        raise ValueError("Invalid latency threshold")

    if type(max_incidents) is not int or max_incidents < 0:
        raise ValueError("Invalid incident limit")

    outcomes = {
        name: Counter() for name in PROBES
    }

    stale = {
        name: Counter() for name in PROBES
    }

    latencies = {
        name: [] for name in PROBES
    }

    unavailable = Counter()
    slow = Counter()

    incidents = []
    incident_count = 0

    for record in records:
        data = record.get("data")

        reasons = []

        if (
            record.get("collector_status") != "collected"
            or not isinstance(data, dict)
        ):
            data = {}

            for name in PROBES:
                outcomes[name]["collector_failed"] += 1

            reasons.append("network_collector_failed")

        else:
            for name in PROBES:
                probe = data.get(name)

                if not isinstance(probe, dict):
                    outcomes[name]["unknown"] += 1
                    reasons.append(f"{name}_unavailable")
                    continue

                status = probe.get("status")

                if status not in ("ok", "failed"):
                    status = "unknown"

                outcomes[name][status] += 1

                if status != "ok":
                    reasons.append(f"{name}_{status}")
                    continue

                stale_value = probe.get("stale_answer")

                stale[name][
                    str(stale_value)
                    if type(stale_value) is bool
                    else "unknown"
                ] += 1

                value = probe.get("query_time_ms")

                if (
                    type(value) not in (int, float)
                    or not math.isfinite(value)
                    or value < 0
                ):
                    unavailable[name] += 1
                    reasons.append(
                        f"{name}_latency_unavailable"
                    )
                    continue

                latencies[name].append(value)

                if value >= slow_ms:
                    slow[name] += 1
                    reasons.append(f"{name}_slow")

        if reasons:
            incident_count += 1

            if len(incidents) < max_incidents:
                incidents.append({
                    "snapshot_id": record.get("snapshot_id"),
                    "started_at_utc": record.get(
                        "started_at_utc"
                    ),
                    "reasons": reasons,
                    "local_dns": data.get("local_dns"),
                    "external_dns": data.get("external_dns"),
                    "gateway": data.get("gateway"),
                    "external_ipv4": data.get("external_ipv4"),
                    "external_ipv6": data.get("external_ipv6"),
                })

    summaries = {}

    for name in PROBES:
        counts = outcomes[name]

        known = counts["ok"] + counts["failed"]
        total = sum(counts.values())

        summaries[name] = {
            "observations": total,
            "outcomes": dict(counts),
            "success_rate_percent": (
                100 * counts["ok"] / known
                if known else None
            ),
            "known_outcome_coverage_percent": (
                100 * known / total
                if total else None
            ),
            "successful_queries_without_latency": (
                unavailable[name]
            ),
            "slow_queries": slow[name],
            "stale_responses": dict(stale[name]),
            "latency_ms": describe_robust(
                latencies[name]
            ),
        }

    return {
        "diagnostic_version": 1,
        "slow_threshold_ms": slow_ms,
        "probes": summaries,
        "potential_incident_count": incident_count,
        "incidents_displayed": len(incidents),
        "incidents": incidents,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--slow-ms", type=float, default=100)
    parser.add_argument("--max-incidents", type=int, default=10)

    args = parser.parse_args()

    history = query_history(
        "network",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete diagnostic history")

    result = analyze_dns(
        history["records"],
        slow_ms=args.slow_ms,
        max_incidents=args.max_incidents,
    )

    result.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
        "source_snapshots": len(history["records"]),
    })

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
