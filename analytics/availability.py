"""Historical service availability and collection reliability."""

import argparse
import json
import socket

from collections import Counter
from datetime import datetime
from pathlib import Path

from analytics.history import query_history
from analytics.system import describe
from database.storage import DEFAULT_DB


from runtime_config import SERVICE_POLICY

EXPECTED_STATES = SERVICE_POLICY


GAP_THRESHOLD_SECONDS = 90


def summarize_service(records, service, expected):
    """Compare sampled service states against operational policy."""

    counts = dict.fromkeys((
        "expected",
        "unexpected",
        "unknown",
        "service_missing",
        "collector_failed",
    ), 0)

    states = Counter()
    load_states = Counter()
    latest = None

    for row in records:
        if row["collector_status"] != "collected":
            outcome = "collector_failed"

        else:
            status = row["data"]["services"].get(service)

            if status is None:
                outcome = "service_missing"

            elif (
                status["error"] is not None
                or status["active_state"] is None
                or status["load_state"] is None
            ):
                outcome = "unknown"

            else:
                active = status["active_state"]
                loaded = status["load_state"]

                states[active] += 1
                load_states[loaded] += 1

                outcome = (
                    "expected"
                    if active == expected and loaded == "loaded"
                    else "unexpected"
                )

        counts[outcome] += 1
        latest = outcome

    known = counts["expected"] + counts["unexpected"]

    return {
        "expected_state": expected,
        "observations": len(records),
        "outcomes": counts,
        "observed_active_states": dict(states),
        "observed_load_states": dict(load_states),
        "expected_state_rate_percent": (
            counts["expected"] * 100 / known
            if known else None
        ),
        "known_outcome_coverage_percent": (
            known * 100 / len(records)
            if records else None
        ),
        "latest_outcome": latest,
    }


def summarize_collection(records):
    """Describe recorded collection outcomes and timing gaps."""

    counts = dict.fromkeys(
        ("complete", "partial", "failed"), 0
    )

    for row in records:
        counts[row["snapshot_status"]] += 1

    gaps = []
    intervals = []
    nonpositive = 0

    for previous, current in zip(records, records[1:]):
        elapsed = (
            datetime.fromisoformat(current["started_at_utc"])
            - datetime.fromisoformat(previous["started_at_utc"])
        ).total_seconds()

        if elapsed <= 0:
            nonpositive += 1
            continue

        intervals.append(elapsed)

        if elapsed > GAP_THRESHOLD_SECONDS:
            gaps.append({
                "start": previous["started_at_utc"],
                "end": current["started_at_utc"],
                "elapsed_seconds": elapsed,
            })

    return {
        "recorded_snapshots": len(records),
        "snapshot_statuses": counts,
        "recorded_completion_rate_percent": (
            counts["complete"] * 100 / len(records)
            if records else None
        ),
        "collection_duration_seconds": describe([
            row["snapshot_duration"] for row in records
        ]),
        "interval_seconds": describe(intervals),
        "nonpositive_intervals": nonpositive,
        "gap_threshold_seconds": GAP_THRESHOLD_SECONDS,
        "gap_count": len(gaps),
        "gaps": gaps,
    }


def summarize_availability(
    *,
    db_path=DEFAULT_DB,
    hostname=None,
    start=None,
    end=None,
    limit=1440,
):
    hostname = (
        hostname if hostname is not None
        else socket.gethostname()
    )

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Hostname must be nonempty")

    history = query_history(
        "host_health",
        db_path=db_path,
        hostname=hostname,
        start=start,
        end=end,
        limit=limit,
    )

    records = history["records"]

    return {
        "hostname": hostname,
        "start": history["start"],
        "end": history["end"],
        "snapshots": history["count"],
        "truncated": history["truncated"],
        "first_observation": (
            records[0]["started_at_utc"] if records else None
        ),
        "last_observation": (
            records[-1]["started_at_utc"] if records else None
        ),
        "collection": summarize_collection(records),
        "services": {
            service: summarize_service(
                records, service, expected
            )
            for service, expected in EXPECTED_STATES.items()
        },
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--hostname")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--limit", type=int, default=1440)

    args = parser.parse_args()

    report = summarize_availability(
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
