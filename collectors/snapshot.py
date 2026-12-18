"""Coordinate independent infrastructure telemetry collectors."""

import json
import socket
import time
import uuid

from datetime import datetime, timezone

from collectors import system_metrics
from collectors import host_health
from collectors import network_metrics


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def execute_collector(collector):
    """Execute one collector and preserve unexpected failures."""

    started = time.perf_counter()

    result = {
        "status": "unknown",
        "data": None,
        "error": None,
    }

    try:
        data = collector()

        if not isinstance(data, dict):
            raise TypeError(
                "Collector must return a dictionary"
            )

        result["status"] = "collected"
        result["data"] = data

    except Exception as exc:
        result["status"] = "failed"
        result["error"] = {
            "type": type(exc).__name__,
            "message": str(exc),
        }

    result["duration_seconds"] = round(
        time.perf_counter() - started, 6
    )

    return result


def collect_snapshot():
    """Collect a unified infrastructure observation."""

    started = time.perf_counter()

    result = {
        "schema_version": 1,
        "snapshot_id": str(uuid.uuid4()),
        "hostname": socket.gethostname(),
        "started_at_utc": utc_now(),
        "collectors": {},
    }

    collectors = (
        ("system", system_metrics.collect_system_metrics),
        ("host_health", host_health.collect_host_health),
        ("network", network_metrics.collect_network_metrics),
    )

    for name, collector in collectors:
        result["collectors"][name] = execute_collector(
            collector
        )

    successful = sum(
        item["status"] == "collected"
        for item in result["collectors"].values()
    )

    total = len(collectors)

    result["collection_summary"] = {
        "total": total,
        "successful": successful,
        "failed": total - successful,
    }

    if successful == total:
        result["status"] = "complete"
    elif successful:
        result["status"] = "partial"
    else:
        result["status"] = "failed"

    result["completed_at_utc"] = utc_now()

    result["duration_seconds"] = round(
        time.perf_counter() - started, 6
    )

    return result


def main():
    snapshot = collect_snapshot()

    print(json.dumps(
        snapshot,
        indent=4,
        allow_nan=False,
    ))

    return 0 if snapshot["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
