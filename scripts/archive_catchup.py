"""Bounded catch-up of production hourly and daily aggregates."""

import argparse
import json

from contextlib import closing
from datetime import datetime, timedelta, UTC
from pathlib import Path

from database.storage import open_database
from scripts import production_archive as production
from scripts.aggregate_archive import read_hours
from scripts.archive_daily import persist_day
from scripts.maintenance_lock import maintenance_lock


DEFAULT_MAX_HOURS = 6
DEFAULT_MAX_DAYS = 2


def floor_hour(timestamp):
    return timestamp.replace(
        minute=0, second=0, microsecond=0
    )


def plan_hours(next_hour, latest, now, limit):
    """Select closed hours supported by the source watermark."""

    cutoff = floor_hour(min(
        latest,
        now - production.PUBLICATION_GRACE,
    ))

    pending = max(
        0,
        (cutoff - next_hour) // timedelta(hours=1),
    )

    selected = [
        (next_hour + timedelta(hours=offset)).isoformat()
        for offset in range(min(pending, limit))
    ]

    return pending, selected


def plan_days(first, last, stored, now, limit):
    """Select complete UTC days not already persisted."""

    current = first.replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    if current < first:
        current += timedelta(days=1)

    selected = []

    while (
        current + timedelta(days=1) <= min(last, now)
        and len(selected) < limit
    ):
        day = current.date().isoformat()

        if day not in stored:
            selected.append(day)

        current += timedelta(days=1)

    return selected


def source_bounds():
    source = Path(production.SOURCE_DB)

    with closing(
        open_database(source, read_only=True)
    ) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        if conn.execute(
            "PRAGMA user_version"
        ).fetchone()[0] != 2:
            raise RuntimeError("Unsupported source schema")

        earliest, latest = conn.execute("""
            SELECT MIN(started_at_utc),
                   MAX(started_at_utc)
            FROM collection_runs
            WHERE hostname = ?
        """, (production.HOSTNAME,)).fetchone()

    if earliest is None or latest is None:
        raise RuntimeError("No source observations")

    return (
        datetime.fromisoformat(earliest),
        datetime.fromisoformat(latest),
    )


def archive_state(root):
    """Inspect archive state while holding its maintenance lock."""

    archive = root / "aggregates.sqlite3"

    production.check_archive_files(root, archive)

    if not archive.is_file():
        raise RuntimeError(
            "Production archive requires explicit initialization"
        )

    hours = read_hours(archive)

    if not hours:
        raise RuntimeError("Production archive is empty")

    next_hour = production.verify_archive_sequence(hours)

    first = datetime.fromisoformat(
        hours[0]["start_utc"]
    )

    with closing(
        open_database(archive, read_only=True)
    ) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        has_daily = conn.execute("""
            SELECT 1 FROM sqlite_schema
            WHERE type = 'table'
              AND name = 'daily_aggregates'
        """).fetchone()

        stored = set()

        if has_daily:
            for hostname, day in conn.execute("""
                SELECT hostname, date_utc
                FROM daily_aggregates
            """):
                if hostname != production.HOSTNAME:
                    raise RuntimeError(
                        "Unexpected daily archive hostname"
                    )

                stored.add(day)

    return archive, first, next_hour, stored


def run_catchup(
    *,
    apply=False,
    max_hours=DEFAULT_MAX_HOURS,
    max_days=DEFAULT_MAX_DAYS,
    now=None,
):
    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    if type(max_hours) is not int or not 1 <= max_hours <= 24:
        raise ValueError("max_hours must be between 1 and 24")

    if type(max_days) is not int or not 1 <= max_days <= 7:
        raise ValueError("max_days must be between 1 and 7")

    root = Path(production.ARCHIVE_ROOT)

    with maintenance_lock(root):
        archive, first, next_hour, stored = archive_state(root)

        earliest, latest = source_bounds()

        if earliest > next_hour or latest < next_hour:
            raise RuntimeError(
                "Raw source does not cover archive boundary"
            )

        pending, hourly_plan = plan_hours(
            next_hour, latest, now, max_hours
        )

        daily_plan = plan_days(
            first, next_hour, stored, now, max_days
        )

    hourly_results = []
    daily_results = []

    if apply:
        # Each hourly publication acquires its own archive lock.
        for start in hourly_plan:
            hourly_results.append(
                production.publish_production_hour(
                    start=start,
                    now=now,
                )
            )

        # Reassess daily eligibility after hourly publication.
        with maintenance_lock(root):
            archive, first, next_hour, stored = archive_state(root)

            daily_plan = plan_days(
                first, next_hour, stored, now, max_days
            )

            for day in daily_plan:
                result = persist_day(
                    archive,
                    production.HOSTNAME,
                    day,
                    now=now,
                )

                daily_results.append({
                    "date_utc": day,
                    "outcome": result["outcome"],
                    "source_snapshots": result[
                        "payload"
                    ]["source_snapshots"],
                })

            production.check_archive_files(root, archive)

    return {
        "mode": "APPLY" if apply else "DRY_RUN",
        "hostname": production.HOSTNAME,
        "status": "complete",
        "evaluated_at_utc": now.isoformat(),
        "source_latest_snapshot_at_utc": latest.isoformat(),
        "initial_hourly_backlog": pending,
        "planned_hours": hourly_plan,
        "planned_days": daily_plan,
        "hourly_results": hourly_results,
        "daily_results": daily_results,
        "hourly_publications": len(hourly_results),
        "daily_publications": len(daily_results),
        "raw_data_deleted": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--max-hours", type=int, default=DEFAULT_MAX_HOURS
    )
    parser.add_argument(
        "--max-days", type=int, default=DEFAULT_MAX_DAYS
    )

    args = parser.parse_args()

    report = run_catchup(
        apply=args.apply,
        max_hours=args.max_hours,
        max_days=args.max_days,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
