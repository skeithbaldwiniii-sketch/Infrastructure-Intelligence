"""Read-only detection of infrastructure connectivity incidents."""

import socket
import argparse
import json

from collections import Counter
from datetime import datetime, timedelta

from analytics.connectivity import PROBES, valid_latency
from analytics.history import query_history


def classify_observation(record):
    """Identify abnormal signals without inferring their causes."""

    data = record.get("data")

    if (
        record.get("collector_status") != "collected"
        or not isinstance(data, dict)
    ):
        return {
            ("network", "collector_unavailable"): None
        }

    signals = {}

    for name, (field, threshold) in PROBES.items():
        probe = data.get(name)

        if not isinstance(probe, dict):
            signals[(name, "probe_unavailable")] = None
            continue

        status = probe.get("status")

        if status == "failed":
            signals[(name, "probe_failed")] = None
            continue

        if status != "ok":
            signals[(name, "probe_unavailable")] = None
            continue

        value = valid_latency(probe, field)

        if value is None:
            signals[(name, "latency_unavailable")] = None
        elif value >= threshold:
            signals[(name, "elevated_latency")] = value

    return signals


def analyze_incidents(
    records,
    *,
    max_gap_seconds=90,
    max_incidents=50,
):
    if type(max_gap_seconds) is not int or max_gap_seconds < 1:
        raise ValueError("Invalid maximum collection gap")

    if type(max_incidents) is not int or max_incidents < 0:
        raise ValueError("Invalid incident limit")

    active = {}
    completed = []

    previous = None
    gaps = 0
    affected_snapshots = 0
    total_snapshots = 0

    for record in records:
        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("Observation timestamp must be UTC")

        total_snapshots += 1

        if previous is not None:
            elapsed = (timestamp - previous).total_seconds()

            if elapsed <= 0:
                raise ValueError(
                    "Observations must be chronological"
                )

            if elapsed > max_gap_seconds:
                gaps += 1
                completed.extend(active.values())
                active.clear()

        signals = classify_observation(record)

        if signals:
            affected_snapshots += 1

        for key in list(active):
            if key not in signals:
                completed.append(active.pop(key))

        for key, value in signals.items():
            if key not in active:
                active[key] = {
                    "probe": key[0],
                    "event_type": key[1],
                    "first_observed_utc": timestamp.isoformat(),
                    "last_observed_utc": timestamp.isoformat(),
                    "observations": 0,
                    "peak_latency_ms": None,
                }

            event = active[key]

            event["last_observed_utc"] = timestamp.isoformat()
            event["observations"] += 1

            peak = event["peak_latency_ms"]

            if value is not None:
                event["peak_latency_ms"] = (
                    value if peak is None else max(peak, value)
                )

        previous = timestamp

    completed.extend(active.values())

    for event in completed:
        first = datetime.fromisoformat(
            event["first_observed_utc"]
        )

        last = datetime.fromisoformat(
            event["last_observed_utc"]
        )

        event["observed_span_seconds"] = (
            last - first
        ).total_seconds()

        event["pattern"] = (
            "isolated"
            if event["observations"] == 1
            else "consecutive"
        )

    completed.sort(
        key=lambda event: (
            event["first_observed_utc"],
            event["probe"],
            event["event_type"],
        )
    )

    return {
        "incident_analysis_version": 1,
        "threshold_policy": "exploratory",
        "source_snapshots": total_snapshots,
        "affected_snapshots": affected_snapshots,
        "collection_gaps": gaps,
        "maximum_gap_seconds": max_gap_seconds,
        "total_episodes": len(completed),
        "episodes_by_type": dict(Counter(
            event["event_type"]
            for event in completed
        )),
        "episodes_by_probe": dict(Counter(
            event["probe"]
            for event in completed
        )),
        "episodes_by_pattern": dict(Counter(
            event["pattern"]
            for event in completed
        )),
        "episodes_displayed": min(
            max_incidents, len(completed)
        ),
        "episodes": completed[:max_incidents],
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--max-incidents", type=int, default=50)

    args = parser.parse_args()

    history = query_history(
        "network",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete incident history")

    result = analyze_incidents(
        history["records"],
        max_incidents=args.max_incidents,
    )

    result.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
