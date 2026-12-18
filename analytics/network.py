"""Historical network throughput analytics."""

import argparse
import json
import math
import socket

from datetime import datetime
from pathlib import Path

from analytics.history import query_history
from analytics.system import describe
from database.storage import DEFAULT_DB


def calculate_intervals(
    records, interface, *, max_gap_seconds=90
):
    """Calculate rates between consecutive network observations."""

    if (
        type(max_gap_seconds) not in (int, float)
        or not math.isfinite(max_gap_seconds)
        or max_gap_seconds <= 0
    ):
        raise ValueError("Invalid maximum interval")

    intervals = []

    for previous, current in zip(records, records[1:]):
        result = {
            "start": previous["started_at_utc"],
            "end": current["started_at_utc"],
            "elapsed_seconds": None,
            "received_bytes": None,
            "sent_bytes": None,
            "download_bps": None,
            "upload_bps": None,
            "status": "unknown",
        }

        intervals.append(result)

        if previous["hostname"] != current["hostname"]:
            result["status"] = "hostname_changed"
            continue

        if (
            previous["collector_status"] != "collected"
            or current["collector_status"] != "collected"
        ):
            result["status"] = "collector_failed"
            continue

        first = previous["data"]
        second = current["data"]

        elapsed = (
            datetime.fromisoformat(second["timestamp_utc"])
            - datetime.fromisoformat(first["timestamp_utc"])
        ).total_seconds()

        result["elapsed_seconds"] = elapsed

        if elapsed <= 0:
            result["status"] = "invalid_interval"
            continue

        if first["boot_time_epoch"] != second["boot_time_epoch"]:
            result["status"] = "reboot_detected"
            continue

        if elapsed > max_gap_seconds:
            result["status"] = "collection_gap"
            continue

        before = first["interfaces"].get(interface)
        after = second["interfaces"].get(interface)

        if before is None or after is None:
            result["status"] = "interface_unavailable"
            continue

        received = after["bytes_received"] - before["bytes_received"]
        sent = after["bytes_sent"] - before["bytes_sent"]

        if received < 0 or sent < 0:
            result["status"] = "counter_reset"
            continue

        result.update({
            "received_bytes": received,
            "sent_bytes": sent,
            "download_bps": received * 8 / elapsed,
            "upload_bps": sent * 8 / elapsed,
            "status": "valid",
        })

    return intervals


def summarize_network(
    *,
    interface="wlan0",
    hostname=None,
    db_path=DEFAULT_DB,
    start=None,
    end=None,
    limit=1440,
    max_gap_seconds=90,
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

    intervals = calculate_intervals(
        history["records"],
        interface,
        max_gap_seconds=max_gap_seconds,
    )

    valid = [
        row for row in intervals
        if row["status"] == "valid"
    ]

    seconds = sum(row["elapsed_seconds"] for row in valid)
    received = sum(row["received_bytes"] for row in valid)
    sent = sum(row["sent_bytes"] for row in valid)

    statuses = {}

    for row in intervals:
        status = row["status"]
        statuses[status] = statuses.get(status, 0) + 1

    return {
        "hostname": hostname,
        "interface": interface,
        "start": history["start"],
        "end": history["end"],
        "snapshots": history["count"],
        "truncated": history["truncated"],
        "valid_intervals": len(valid),
        "excluded_intervals": len(intervals) - len(valid),
        "interval_statuses": statuses,
        "observed_seconds": seconds,
        "observed_received_bytes": received,
        "observed_sent_bytes": sent,
        "weighted_download_bps": (
            received * 8 / seconds if seconds else None
        ),
        "weighted_upload_bps": (
            sent * 8 / seconds if seconds else None
        ),
        "download_bps": describe([
            row["download_bps"] for row in intervals
        ]),
        "upload_bps": describe([
            row["upload_bps"] for row in intervals
        ]),
        "intervals": intervals,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--interface", default="wlan0")
    parser.add_argument("--hostname")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--limit", type=int, default=1440)
    parser.add_argument("--max-gap-seconds", type=float, default=90)
    parser.add_argument("--show-intervals", action="store_true")

    args = parser.parse_args()

    report = summarize_network(
        interface=args.interface,
        hostname=args.hostname,
        db_path=args.db,
        start=args.start,
        end=args.end,
        limit=args.limit,
        max_gap_seconds=args.max_gap_seconds,
    )

    if not args.show_intervals:
        report.pop("intervals")

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
