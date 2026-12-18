"""Rehearse persistent hourly aggregates from verified backups."""

import argparse
import hashlib
import json
import os
import sqlite3

from contextlib import closing
from datetime import datetime, timedelta, UTC
from pathlib import Path

from analytics.aggregation import (
    hour_boundary,
    summarize_hourly,
)
from analytics.hardware_aggregation import (
    summarize_hourly_hardware,
)
from analytics.dns_aggregation import summarize_hourly_dns
from analytics.network_aggregation import (
    summarize_hourly_network,
)
from database.storage import open_database
from database.archive_capacity import enforce_archive_capacity
from scripts.backup_rotation import verify_bundle
from scripts.maintenance_lock import maintenance_lock
from scripts.rehearse_backup import checksum


ARCHIVE_VERSION = 1
APPLICATION_ID = 0x49494147

INTERFACES = ("wlan0", "tailscale0")


def encode_payload(payload):
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def payload_checksum(encoded):
    return hashlib.sha256(
        encoded.encode("utf-8")
    ).hexdigest()


def build_hour(source, hostname, start, now=None):
    """Generate a unified aggregate from a stable source."""

    first = hour_boundary(start)
    last = first + timedelta(hours=1)

    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    if last > now:
        raise ValueError("Aggregation hour is not closed")

    options = {
        "db_path": source,
        "hostname": hostname,
        "start": first.isoformat(),
        "end": last.isoformat(),
    }

    reports = {
        "system": summarize_hourly(**options),
        "hardware": summarize_hourly_hardware(**options),
        "dns": summarize_hourly_dns(**options),
    }

    for interface in INTERFACES:
        reports[f"network_{interface}"] = (
            summarize_hourly_network(
                interface=interface,
                **options,
            )
        )

    counts = set()
    buckets = {}

    for name, report in reports.items():
        if (
            report["hostname"] != hostname
            or len(report["buckets"]) != 1
        ):
            raise RuntimeError("Unexpected aggregate identity")

        bucket = report["buckets"][0]

        if (
            bucket["start_utc"] != first.isoformat()
            or bucket["end_utc"] != last.isoformat()
        ):
            raise RuntimeError("Aggregate window mismatch")

        if bucket["snapshots"] != report["source_snapshots"]:
            raise RuntimeError("Aggregate count mismatch")

        counts.add(bucket["snapshots"])
        buckets[name] = bucket

    if len(counts) != 1:
        raise RuntimeError("Source observation counts differ")

    return {
        "aggregate_version": ARCHIVE_VERSION,
        "hostname": hostname,
        "start_utc": first.isoformat(),
        "end_utc": last.isoformat(),
        "source_snapshots": counts.pop(),
        "categories": buckets,
    }


def write_archive(path, payload):
    """Create a new archive without overwriting existing files."""

    path = Path(path)

    encoded = encode_payload(payload)
    digest = payload_checksum(encoded)

    fd = os.open(
        path,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        0o600,
    )

    os.close(fd)

    try:
        with closing(sqlite3.connect(path)) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                enforce_archive_capacity(conn, path)

                conn.execute(f"""
                    PRAGMA application_id = {APPLICATION_ID}
                """)

                conn.execute(f"""
                    PRAGMA user_version = {ARCHIVE_VERSION}
                """)

                conn.execute("""
                    CREATE TABLE hourly_aggregates (
                        hostname TEXT NOT NULL,
                        start_utc TEXT NOT NULL,
                        end_utc TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                            CHECK(json_valid(payload_json)),
                        payload_sha256 TEXT NOT NULL
                            CHECK(length(payload_sha256) = 64),
                        PRIMARY KEY(hostname, start_utc)
                    ) STRICT, WITHOUT ROWID
                """)

                conn.execute("""
                    INSERT INTO hourly_aggregates (
                        hostname,
                        start_utc,
                        end_utc,
                        payload_json,
                        payload_sha256
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    payload["hostname"],
                    payload["start_utc"],
                    payload["end_utc"],
                    encoded,
                    digest,
                ))

        restored = read_archive(path)

        if restored != payload:
            raise RuntimeError("Archive roundtrip mismatch")

    except BaseException:
        path.unlink(missing_ok=True)
        raise


def read_archive(path):
    """Independently verify and read a rehearsal archive."""

    with closing(
        open_database(path, read_only=True)
    ) as conn:

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        application = conn.execute(
            "PRAGMA application_id"
        ).fetchone()[0]

        version = conn.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        if (
            application != APPLICATION_ID
            or version != ARCHIVE_VERSION
        ):
            raise RuntimeError("Unsupported aggregate archive")

        if conn.execute(
            "PRAGMA integrity_check"
        ).fetchall() != [("ok",)]:
            raise RuntimeError("Archive integrity check failed")

        rows = conn.execute("""
            SELECT hostname,
                   start_utc,
                   end_utc,
                   payload_json,
                   payload_sha256
            FROM hourly_aggregates
        """).fetchall()

    if len(rows) != 1:
        raise RuntimeError("Expected one rehearsal aggregate")

    hostname, start, end, encoded, digest = rows[0]

    if payload_checksum(encoded) != digest:
        raise RuntimeError("Aggregate checksum mismatch")

    payload = json.loads(encoded)

    if (
        payload["hostname"] != hostname
        or payload["start_utc"] != start
        or payload["end_utc"] != end
    ):
        raise RuntimeError("Stored aggregate identity mismatch")

    return payload


def create_archive(
    *,
    bundle,
    archive,
    hostname,
    start,
    now=None,
):
    bundle = Path(bundle)
    archive = Path(archive)

    with maintenance_lock(bundle.parent):
        verify_bundle(bundle)

        source = bundle / "telemetry.sqlite3"
        before = checksum(source)

        payload = build_hour(
            source, hostname, start, now=now
        )

        if checksum(source) != before:
            raise RuntimeError("Backup changed during aggregation")

        payload["source_database_sha256"] = before

        write_archive(archive, payload)

    return {
        "mode": "REHEARSAL_ONLY",
        "status": "verified",
        "archive": str(archive.resolve()),
        "archive_size_bytes": archive.stat().st_size,
        "archive_sha256": checksum(archive),
        "source_database_sha256": before,
        "hostname": hostname,
        "start_utc": payload["start_utc"],
        "end_utc": payload["end_utc"],
        "source_snapshots": payload["source_snapshots"],
        "categories": sorted(payload["categories"]),
        "roundtrip_verified": True,
        "production_modified": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--source-bundle", type=Path, required=True
    )

    parser.add_argument(
        "--archive", type=Path, required=True
    )

    parser.add_argument("--hostname", required=True)
    parser.add_argument("--start", required=True)

    args = parser.parse_args()

    report = create_archive(
        bundle=args.source_bundle,
        archive=args.archive,
        hostname=args.hostname,
        start=args.start,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
