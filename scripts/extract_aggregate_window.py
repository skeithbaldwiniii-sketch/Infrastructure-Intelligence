"""Extract a bounded, consistent telemetry source for aggregation."""

import argparse
import json
import os
import sqlite3

from contextlib import closing
from datetime import datetime, timedelta, UTC
from pathlib import Path

from analytics.aggregation import hour_boundary
from database.storage import DEFAULT_DB, open_database
from scripts.rehearse_backup import checksum
from scripts.rehearse_aggregate_archive import build_hour
from scripts.window_provenance import fingerprint_window


MAX_SNAPSHOTS = 10000

TABLES = (
    "system_metrics",
    "collection_runs",
    "collector_results",
)

COLLECTORS = {"system", "host_health", "network"}


def extract_hour(
    *,
    source,
    destination,
    hostname,
    start,
    now=None,
):
    source = Path(source).resolve(strict=True)
    destination = Path(destination)

    if destination.resolve() in (
        source,
        DEFAULT_DB.resolve(),
    ):
        raise ValueError("Unsafe extract destination")

    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Invalid hostname")

    first = hour_boundary(start)
    last = first + timedelta(hours=1)

    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    if last > now:
        raise ValueError("Aggregation hour is not closed")

    lower = first.isoformat(timespec="microseconds")
    upper = last.isoformat(timespec="microseconds")

    with closing(
        open_database(source, read_only=True)
    ) as conn:
        conn.row_factory = sqlite3.Row

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        version = conn.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        if version != 2:
            raise RuntimeError("Unsupported source schema")

        latest = conn.execute("""
            SELECT MAX(started_at_utc)
            FROM collection_runs
            WHERE hostname = ?
        """, (hostname,)).fetchone()[0]

        if (
            latest is None
            or datetime.fromisoformat(latest) < last
        ):
            raise RuntimeError(
                "Source does not extend through hour end"
            )

        definitions = {}

        for table in TABLES:
            definition = conn.execute("""
                SELECT sql
                FROM sqlite_schema
                WHERE type = 'table' AND name = ?
            """, (table,)).fetchone()

            if definition is None:
                raise RuntimeError(
                    f"Missing source table: {table}"
                )

            definitions[table] = definition[0]

        records = conn.execute("""
            SELECT *
            FROM collection_runs
            WHERE hostname = ?
              AND started_at_utc >= ?
              AND started_at_utc < ?
            ORDER BY started_at_utc, snapshot_id
            LIMIT ?
        """, (
            hostname,
            lower,
            upper,
            MAX_SNAPSHOTS + 1,
        )).fetchall()

        if len(records) > MAX_SNAPSHOTS:
            raise RuntimeError("Extraction limit exceeded")

        previous = conn.execute("""
            SELECT *
            FROM collection_runs
            WHERE hostname = ?
              AND started_at_utc < ?
            ORDER BY started_at_utc DESC, snapshot_id DESC
            LIMIT 1
        """, (
            hostname,
            lower,
        )).fetchone()

        selected = (
            [previous] + records
            if previous is not None
            else records
        )

        results = []

        for record in selected:
            children = conn.execute("""
                SELECT *
                FROM collector_results
                WHERE snapshot_id = ?
                ORDER BY collector_name
            """, (
                record["snapshot_id"],
            )).fetchall()

            if (
                len(children) != len(COLLECTORS)
                or {
                    child["collector_name"]
                    for child in children
                } != COLLECTORS
            ):
                raise RuntimeError(
                    "Incomplete source collector records"
                )

            results.extend(children)

    # All source data is now materialized from one transaction.
    # Release the production read lock before writing the extract.

    fd = os.open(
        destination,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        0o600,
    )
    os.close(fd)

    try:
        with closing(sqlite3.connect(destination)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")

            with conn:
                conn.execute("BEGIN IMMEDIATE")

                for table in TABLES:
                    conn.execute(definitions[table])

                conn.execute("PRAGMA user_version = 2")

                for table, rows in (
                    ("collection_runs", selected),
                    ("collector_results", results),
                ):
                    if rows:
                        placeholders = ",".join(
                            "?" for _ in rows[0]
                        )

                        conn.executemany(
                            f"INSERT INTO {table} "
                            f"VALUES ({placeholders})",
                            [tuple(row) for row in rows],
                        )

            if conn.execute(
                "PRAGMA integrity_check"
            ).fetchall() != [("ok",)]:
                raise RuntimeError("Extract integrity failure")

            if conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall():
                raise RuntimeError("Extract foreign key failure")

        payload = build_hour(
            destination,
            hostname,
            first.isoformat(),
            now=now,
        )

        if payload["source_snapshots"] != len(records):
            raise RuntimeError("Extract snapshot count mismatch")

        provenance = fingerprint_window(
            source=destination,
            hostname=hostname,
            start=first.isoformat(),
        )

        if provenance["source_snapshots"] != len(records):
            raise RuntimeError("Provenance snapshot count mismatch")

        expected_previous = (
            previous["snapshot_id"]
            if previous is not None else None
        )

        if provenance["preceding_snapshot_id"] != expected_previous:
            raise RuntimeError("Provenance preceding snapshot mismatch")

    except BaseException:
        destination.unlink(missing_ok=True)
        raise

    return {
        "mode": "REHEARSAL_ONLY",
        "status": "verified",
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": len(records),
        "preceding_snapshot_included": previous is not None,
        "extracted_snapshots": len(selected),
        "extracted_collector_results": len(results),
        "source_latest_snapshot_at_utc": latest,
        "extract": str(destination.resolve()),
        "extract_size_bytes": destination.stat().st_size,
        "extract_sha256": checksum(destination),
        "window_provenance": provenance,
        "categories": sorted(payload["categories"]),
        "source_access": "read_only",
        "published_to_archive": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--source", type=Path, default=DEFAULT_DB
    )
    parser.add_argument(
        "--destination", type=Path, required=True
    )
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--start", required=True)

    args = parser.parse_args()

    report = extract_hour(
        source=args.source,
        destination=args.destination,
        hostname=args.hostname,
        start=args.start,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
