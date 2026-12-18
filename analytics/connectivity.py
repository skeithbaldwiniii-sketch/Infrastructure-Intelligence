"""Network performance and latency co-occurrence analysis."""

import socket
import argparse
import json
import math

from collections import Counter

from analytics.history import query_history
from analytics.robust import describe_robust


PROBES = {
    "local_dns": ("query_time_ms", 100),
    "external_dns": ("query_time_ms", 100),
    "gateway": ("latency_avg_ms", 30),
    "external_ipv4": ("latency_ms", 100),
    "external_ipv6": ("latency_ms", 100),
}

PAIRS = (
    ("external_dns", "external_ipv6"),
    ("external_dns", "external_ipv4"),
    ("local_dns", "external_ipv4"),
    ("local_dns", "external_ipv6"),
    ("gateway", "external_dns"),
    ("external_ipv4", "external_ipv6"),
)


def valid_latency(probe, field):
    if not isinstance(probe, dict):
        return None

    if probe.get("status") != "ok":
        return None

    value = probe.get(field)

    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < 0
    ):
        return None

    return value


def percentage(numerator, denominator):
    return (
        100 * numerator / denominator
        if denominator else None
    )


def summarize_pair(rows, first, second):
    """Compare slow observations using valid paired samples only."""

    counts = {
        "both_slow": 0,
        "first_only_slow": 0,
        "second_only_slow": 0,
        "neither_slow": 0,
        "excluded": 0,
    }

    for row in rows:
        a = row[first]
        b = row[second]

        if a is None or b is None:
            counts["excluded"] += 1
        elif a and b:
            counts["both_slow"] += 1
        elif a:
            counts["first_only_slow"] += 1
        elif b:
            counts["second_only_slow"] += 1
        else:
            counts["neither_slow"] += 1

    both = counts["both_slow"]
    first_only = counts["first_only_slow"]
    second_only = counts["second_only_slow"]
    neither = counts["neither_slow"]

    paired = both + first_only + second_only + neither

    return {
        "first_probe": first,
        "second_probe": second,
        "paired_observations": paired,
        **counts,
        "paired_coverage_percent": percentage(
            paired, len(rows)
        ),
        "second_slow_overall_percent": percentage(
            both + second_only, paired
        ),
        "second_slow_when_first_slow_percent": percentage(
            both, both + first_only
        ),
        "second_slow_when_first_normal_percent": percentage(
            second_only, second_only + neither
        ),
    }


def analyze_connectivity(records):
    outcomes = {
        name: Counter() for name in PROBES
    }

    samples = {
        name: [] for name in PROBES
    }

    slow_counts = Counter()
    paired_rows = []

    for record in records:
        data = record.get("data")

        collected = (
            record.get("collector_status") == "collected"
            and isinstance(data, dict)
        )

        row = {}

        for name, (field, threshold) in PROBES.items():
            value = None

            if not collected:
                outcomes[name]["collector_failed"] += 1

            else:
                probe = data.get(name)

                status = (
                    probe.get("status")
                    if isinstance(probe, dict)
                    else None
                )

                if status not in ("ok", "failed"):
                    status = "unknown"

                outcomes[name][status] += 1

                value = valid_latency(probe, field)

            if value is None:
                row[name] = None
                continue

            samples[name].append(value)

            is_slow = value >= threshold
            row[name] = is_slow

            if is_slow:
                slow_counts[name] += 1

        paired_rows.append(row)

    summaries = {}

    for name, (_, threshold) in PROBES.items():
        counts = outcomes[name]

        known = counts["ok"] + counts["failed"]
        total = sum(counts.values())

        summaries[name] = {
            "observations": total,
            "outcomes": dict(counts),
            "success_rate_percent": percentage(
                counts["ok"], known
            ),
            "known_outcome_coverage_percent": percentage(
                known, total
            ),
            "valid_latency_samples": len(samples[name]),
            "successful_without_latency": (
                counts["ok"] - len(samples[name])
            ),
            "slow_threshold_ms": threshold,
            "slow_observations": slow_counts[name],
            "slow_rate_percent": percentage(
                slow_counts[name], len(samples[name])
            ),
            "latency_ms": describe_robust(samples[name]),
        }

    return {
        "analysis_version": 1,
        "source_snapshots": len(paired_rows),
        "threshold_policy": "exploratory",
        "probes": summaries,
        "co_occurrences": {
            f"{first}__{second}": summarize_pair(
                paired_rows, first, second
            )
            for first, second in PAIRS
        },
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)

    args = parser.parse_args()

    history = query_history(
        "network",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete connectivity history")

    result = analyze_connectivity(history["records"])

    result.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
