"""Historical DNS performance and reliability analysis."""

import argparse
import json
import socket

from collections import Counter
from pathlib import Path

from analytics.history import query_history
from analytics.system import describe
from database.storage import DEFAULT_DB


DNS_PROBES = ("local_dns", "external_dns")


def summarize_probe(records, probe_name):
    """Summarize DNS outcomes without hiding missing measurements."""

    if probe_name not in DNS_PROBES:
        raise ValueError("Unknown DNS probe")

    counts = {
        "ok": 0,
        "failed": 0,
        "unknown": 0,
        "collector_failed": 0,
    }

    stale = {
        "stale_signal": 0,
        "no_stale_signal": 0,
        "unknown": 0,
    }

    response_codes = Counter()
    latencies = []

    for row in records:
        if row["collector_status"] != "collected":
            counts["collector_failed"] += 1
            latencies.append(None)
            continue

        probe = row["data"][probe_name]
        status = probe["status"]

        if status not in ("ok", "failed", "unknown"):
            raise ValueError("Invalid DNS probe status")

        counts[status] += 1

        code = probe["response_code"]

        if code is not None:
            response_codes[code] += 1

        if status != "ok":
            latencies.append(None)
            continue

        latencies.append(probe["query_time_ms"])

        flag = probe["stale_answer"]

        if flag is True:
            stale["stale_signal"] += 1
        elif flag is False:
            stale["no_stale_signal"] += 1
        else:
            stale["unknown"] += 1

    known = counts["ok"] + counts["failed"]

    classified_stale = (
        stale["stale_signal"] + stale["no_stale_signal"]
    )

    return {
        "observations": len(records),
        "outcomes": counts,
        "success_rate_percent": (
            counts["ok"] * 100 / known if known else None
        ),
        "known_outcome_coverage_percent": (
            known * 100 / len(records) if records else None
        ),
        "response_codes": dict(response_codes),
        "successful_response_latency_ms": describe(latencies),
        "successful_response_stale_signals": stale,
        "stale_signal_rate_percent": (
            stale["stale_signal"] * 100 / classified_stale
            if classified_stale else None
        ),
    }


def summarize_dns(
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
        "network",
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
        "probes": {
            name: summarize_probe(records, name)
            for name in DNS_PROBES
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

    report = summarize_dns(
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
