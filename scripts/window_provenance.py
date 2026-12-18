"""Stable logical fingerprints for historical telemetry windows."""

import argparse
import json
import sqlite3

from contextlib import closing
from datetime import timedelta
from pathlib import Path

from analytics.aggregation import hour_boundary
from database.storage import open_database
from scripts.rehearse_aggregate_archive import (
    encode_payload,
    payload_checksum,
)


PROVENANCE_VERSION = 1
MAX_SNAPSHOTS = 10000

COLLECTORS = {"system", "host_health", "network"}


def snapshot_content(conn, row):
    """Capture the complete stored contents of one snapshot."""

    children = conn.execute("""
        SELECT *
        FROM collector_results
        WHERE snapshot_id = ?
        ORDER BY collector_name
    """, (row["snapshot_id"],)).fetchall()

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

    return {
        "snapshot": dict(row),
        "collectors": [
            dict(child) for child in children
        ],
    }


def fingerprint_window(*, source, hostname, start):
    """Hash logical source records, not SQLite file layout."""

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Invalid hostname")

    first = hour_boundary(start)
    last = first + timedelta(hours=1)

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

        rows = conn.execute("""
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

        if len(rows) > MAX_SNAPSHOTS:
            raise RuntimeError("Provenance window limit exceeded")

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

        content = {
            "provenance_version": PROVENANCE_VERSION,
            "source_schema_version": version,
            "hostname": hostname,
            "start_utc": first.isoformat(),
            "end_utc": last.isoformat(),
            "preceding_snapshot": (
                snapshot_content(conn, previous)
                if previous is not None else None
            ),
            "snapshots": [
                snapshot_content(conn, row)
                for row in rows
            ],
        }

    digest = payload_checksum(
        encode_payload(content)
    )

    return {
        "provenance_version": PROVENANCE_VERSION,
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": len(rows),
        "preceding_snapshot_id": (
            previous["snapshot_id"]
            if previous is not None else None
        ),
        "source_window_sha256": digest,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--start", required=True)

    args = parser.parse_args()

    report = fingerprint_window(
        source=args.source,
        hostname=args.hostname,
        start=args.start,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
