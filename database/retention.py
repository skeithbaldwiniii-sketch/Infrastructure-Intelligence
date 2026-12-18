"""Controlled retention maintenance for V2 telemetry."""

import argparse
import json

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from database.snapshot_storage import open_candidate


RETENTION_DAYS = 90
BATCH_SIZE = 2000


def maintain_retention(
    db_path,
    *,
    days=RETENTION_DAYS,
    batch_size=BATCH_SIZE,
    apply=False,
    now=None,
    production_dry_run=False,
):
    """Inspect or remove expired unified snapshots."""

    if production_dry_run and apply:
        raise RuntimeError(
            "Production retention deletion is not authorized"
        )

    if type(days) is not int or days <= 0:
        raise ValueError("Retention days must be positive")

    if (
        type(batch_size) is not int
        or not 1 <= batch_size <= 10000
    ):
        raise ValueError("Invalid deletion batch size")

    now = now if now is not None else datetime.now(
        timezone.utc
    )

    if now.utcoffset() != timedelta(0):
        raise ValueError("Retention clock must be UTC")

    cutoff = (
        now - timedelta(days=days)
    ).isoformat(timespec="microseconds")

    with closing(
        open_candidate(
            db_path,
            read_only=not apply,
            allow_production=production_dry_run,
        )
    ) as connection:

        with connection:
            connection.execute(
                "BEGIN IMMEDIATE" if apply else "BEGIN"
            )

            eligible = connection.execute(
                """
                SELECT COUNT(*)
                FROM collection_runs
                WHERE started_at_utc < ?
                """,
                (cutoff,),
            ).fetchone()[0]

            deleted = 0

            if apply and eligible:
                cursor = connection.execute(
                    """
                    DELETE FROM collection_runs
                    WHERE snapshot_id IN (
                        SELECT snapshot_id
                        FROM collection_runs
                        WHERE started_at_utc < ?
                        ORDER BY started_at_utc, snapshot_id
                        LIMIT ?
                    )
                    """,
                    (cutoff, batch_size),
                )

                deleted = cursor.rowcount

    return {
        "database": str(Path(db_path).resolve()),
        "mode": "APPLY" if apply else "DRY_RUN",
        "retention_days": days,
        "cutoff_utc": cutoff,
        "eligible_snapshots": eligible,
        "deleted_snapshots": deleted,
        "remaining_expired_snapshots": eligible - deleted,
        "batch_size": batch_size,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Telemetry retention maintenance"
    )

    parser.add_argument(
        "--db", type=Path, required=True
    )

    parser.add_argument(
        "--days", type=int, default=RETENTION_DAYS
    )

    parser.add_argument(
        "--batch-size", type=int, default=BATCH_SIZE
    )

    parser.add_argument(
        "--apply", action="store_true"
    )

    parser.add_argument(
        "--production-dry-run",
        action="store_true",
        help="Authorize read-only production retention assessment",
    )

    args = parser.parse_args()

    report = maintain_retention(
        args.db,
        days=args.days,
        batch_size=args.batch_size,
        apply=args.apply,
        production_dry_run=args.production_dry_run,
    )

    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
