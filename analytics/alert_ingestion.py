"""Bounded, reconciled ingestion for persistent shadow alerts."""

import argparse
import json

from datetime import datetime, timedelta, UTC
from pathlib import Path

from scripts.maintenance_lock import maintenance_lock

from analytics.history import query_history
from analytics.alert_store import (
    apply_batch,
    audit_source_hour,
    inspect_store,
    parse_utc,
)


DEFAULT_MAX_HOURS = 6
DEFAULT_AUDIT_HOURS = 24
SETTLING_MINUTES = 5
STALE_SOURCE_SECONDS = 180


def floor_hour(timestamp):
    return timestamp.replace(
        minute=0,
        second=0,
        microsecond=0,
    )


def read_hour(hostname, start):
    history = query_history(
        "network",
        hostname=hostname,
        start=start.isoformat(),
        end=(start + timedelta(hours=1)).isoformat(),
        limit=10000,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete source hour")

    return history["records"]


def _run_ingestion(
    path,
    *,
    start=None,
    now=None,
    max_hours=DEFAULT_MAX_HOURS,
    audit_hours=DEFAULT_AUDIT_HOURS,
):
    if type(max_hours) is not int or not 1 <= max_hours <= 24:
        raise ValueError("Invalid ingestion hour limit")

    if type(audit_hours) is not int or not 1 <= audit_hours <= 168:
        raise ValueError("Invalid audit hour limit")

    now = datetime.now(UTC) if now is None else now

    if now.utcoffset() != timedelta(0):
        raise ValueError("Ingestion time must be UTC")

    initial = inspect_store(path)

    hostname = initial["hostname"]
    source_end = initial["source_end_utc"]

    audited = []

    if source_end is None:
        if initial["processed_snapshots"]:
            raise RuntimeError("Existing unguarded alert history")

        if start is None:
            raise ValueError("Initial source hour required")

        next_hour = parse_utc(start)

        if next_hour != floor_hour(next_hour):
            raise ValueError("Initial source must start on an hour")

    else:
        if start is not None:
            raise ValueError("Existing checkpoint determines start")

        next_hour = parse_utc(source_end)

        first = parse_utc(
            initial["first_source_hour_utc"]
        )

        audit_start = max(
            first,
            next_hour - timedelta(hours=audit_hours),
        )

        current = audit_start

        # Reconcile existing history before advancing anything.
        while current < next_hour:
            result = audit_source_hour(
                path,
                start=current.isoformat(),
                records=read_hour(hostname, current),
            )

            audited.append(result)
            current += timedelta(hours=1)

    latest = query_history(
        "network",
        hostname=hostname,
        end=now.isoformat(),
        limit=1,
    )["records"]

    publications = []

    if latest:
        source_latest = parse_utc(
            latest[-1]["started_at_utc"]
        )

        cutoff = min(
            floor_hour(
                now - timedelta(minutes=SETTLING_MINUTES)
            ),
            floor_hour(source_latest),
        )

        for _ in range(max_hours):
            if next_hour >= cutoff:
                break

            records = read_hour(hostname, next_hour)

            has_history = (
                initial["verified_source_hours"] > 0
                or bool(publications)
            )

            if not has_history and not records:
                raise RuntimeError("Initial source hour is empty")

            previous = (
                read_hour(
                    hostname,
                    next_hour - timedelta(hours=1),
                )
                if has_history else None
            )

            result = apply_batch(
                path,
                records,
                source_hour=next_hour.isoformat(),
                previous_records=previous,
            )

            publications.append({
                "start_utc": next_hour.isoformat(),
                "snapshots": result["batch_snapshots"],
                "events": result["batch_events"],
            })

            next_hour += timedelta(hours=1)

        remaining = max(
            0,
            int((cutoff - next_hour).total_seconds() // 3600),
        )

    else:
        source_latest = None
        cutoff = None
        remaining = None

    final = inspect_store(path)

    source_age = (
        (now - source_latest).total_seconds()
        if source_latest is not None else None
    )

    if source_age is None:
        source_status = "unavailable"
    elif source_age > STALE_SOURCE_SECONDS:
        source_status = "stale"
    else:
        source_status = "fresh"

    return {
        "alert_ingestion_version": 1,
        "mode": "persistent_shadow",
        "hostname": hostname,
        "evaluated_at_utc": now.isoformat(),
        "source_latest_utc": (
            source_latest.isoformat()
            if source_latest is not None else None
        ),
        "eligible_end_utc": (
            cutoff.isoformat()
            if cutoff is not None else None
        ),
        "source_freshness": {
            "status": source_status,
            "age_seconds": source_age,
            "stale_threshold_seconds": STALE_SOURCE_SECONDS,
        },
        "reconciled_hours": len(audited),
        "published_hours": len(publications),
        "remaining_eligible_hours": remaining,
        "publications": publications,
        "processed_snapshots": final["processed_snapshots"],
        "verified_source_hours": final["verified_source_hours"],
        "source_end_utc": final["source_end_utc"],
        "unresolved_alerts": final["unresolved_alerts"],
        "notifications_sent": 0,
    }



def run_ingestion(
    path,
    *,
    start=None,
    now=None,
    max_hours=DEFAULT_MAX_HOURS,
    audit_hours=DEFAULT_AUDIT_HOURS,
):
    path = Path(path).absolute()

    with maintenance_lock(path.parent):
        return _run_ingestion(
            path,
            start=start,
            now=now,
            max_hours=max_hours,
            audit_hours=audit_hours,
        )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--store", required=True)
    parser.add_argument("--start")
    parser.add_argument("--max-hours", type=int, default=6)
    parser.add_argument("--audit-hours", type=int, default=24)
    parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    if not args.apply:
        parser.error("--apply required to advance alert storage")

    result = run_ingestion(
        args.store,
        start=args.start,
        max_hours=args.max_hours,
        audit_hours=args.audit_hours,
    )

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
