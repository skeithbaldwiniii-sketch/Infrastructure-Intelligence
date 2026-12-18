"""Incremental storage of verified hourly aggregates."""

import argparse
import json
import re

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from analytics.aggregation import hour_boundary
from database.storage import open_database
from database.archive_capacity import enforce_archive_capacity
from scripts.backup_rotation import verify_bundle
from scripts.maintenance_lock import maintenance_lock
from scripts.rehearse_backup import checksum
from scripts.rehearse_aggregate_archive import (
    APPLICATION_ID,
    ARCHIVE_VERSION,
    build_hour,
    encode_payload,
    payload_checksum,
)


CATEGORIES = {
    "system",
    "hardware",
    "dns",
    "network_wlan0",
    "network_tailscale0",
}


def validate_payload(payload):
    """Validate aggregate identity and category consistency."""

    if payload["aggregate_version"] != ARCHIVE_VERSION:
        raise ValueError("Unsupported aggregate version")

    hostname = payload["hostname"]

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Invalid hostname")

    start = hour_boundary(payload["start_utc"])
    end = hour_boundary(payload["end_utc"])

    if end - start != timedelta(hours=1):
        raise ValueError("Invalid aggregate duration")

    if (
        payload["start_utc"] != start.isoformat()
        or payload["end_utc"] != end.isoformat()
    ):
        raise ValueError("Noncanonical aggregate timestamps")

    count = payload["source_snapshots"]

    if type(count) is not int or count < 0:
        raise ValueError("Invalid source snapshot count")

    digest = payload["source_database_sha256"]

    if not isinstance(digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", digest
    ):
        raise ValueError("Invalid source checksum")

    if "window_provenance" in payload:
        provenance = payload["window_provenance"]

        if not isinstance(provenance, dict):
            raise ValueError("Invalid window provenance")

        if (
            type(provenance.get("provenance_version")) is not int
            or provenance["provenance_version"] != 1
        ):
            raise ValueError("Unsupported provenance version")

        for field in (
            "hostname",
            "start_utc",
            "end_utc",
            "source_snapshots",
        ):
            if provenance.get(field) != payload[field]:
                raise ValueError("Window provenance identity mismatch")

        window_digest = provenance.get("source_window_sha256")

        if not isinstance(window_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", window_digest
        ):
            raise ValueError("Invalid window provenance checksum")

        previous = provenance.get("preceding_snapshot_id")

        if previous is not None and (
            not isinstance(previous, str) or not previous
        ):
            raise ValueError("Invalid preceding snapshot identity")

    categories = payload["categories"]

    if set(categories) != CATEGORIES:
        raise ValueError("Unexpected aggregate categories")

    for name, bucket in categories.items():
        if (
            bucket["start_utc"] != payload["start_utc"]
            or bucket["end_utc"] != payload["end_utc"]
            or bucket["snapshots"] != count
        ):
            raise ValueError(
                f"Aggregate category mismatch: {name}"
            )


def verify_schema(conn):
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


def decode_row(row):
    hostname, start, end, encoded, digest = row

    if payload_checksum(encoded) != digest:
        raise RuntimeError("Aggregate checksum mismatch")

    payload = json.loads(encoded)

    validate_payload(payload)

    if (
        payload["hostname"] != hostname
        or payload["start_utc"] != start
        or payload["end_utc"] != end
    ):
        raise RuntimeError("Stored aggregate identity mismatch")

    return payload


def read_hours(path):
    """Verify and retrieve all archived hours."""

    with closing(
        open_database(path, read_only=True)
    ) as conn:

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        verify_schema(conn)

        if conn.execute(
            "PRAGMA integrity_check"
        ).fetchall() != [("ok",)]:
            raise RuntimeError("Archive integrity check failed")

        rows = conn.execute("""
            SELECT hostname, start_utc, end_utc,
                   payload_json, payload_sha256
            FROM hourly_aggregates
            ORDER BY hostname, start_utc
        """).fetchall()

        return [decode_row(row) for row in rows]


def same_aggregate(first, second):
    """Compare logical aggregate identity while retaining physical provenance."""

    if (
        "window_provenance" not in first
        or "window_provenance" not in second
    ):
        return encode_payload(first) == encode_payload(second)

    left = dict(first)
    right = dict(second)

    left.pop("source_database_sha256")
    right.pop("source_database_sha256")

    return encode_payload(left) == encode_payload(right)


def append_hour(path, payload):
    """Insert a new hour or verify an identical existing record."""

    validate_payload(payload)

    path = Path(path)

    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_nlink != 1
    ):
        raise RuntimeError("Unsafe archive path")

    encoded = encode_payload(payload)
    digest = payload_checksum(encoded)

    with closing(open_database(path)) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")

            verify_schema(conn)

            existing = conn.execute("""
                SELECT hostname, start_utc, end_utc,
                       payload_json, payload_sha256
                FROM hourly_aggregates
                WHERE hostname = ? AND start_utc = ?
            """, (
                payload["hostname"],
                payload["start_utc"],
            )).fetchone()

            if existing is not None:
                stored = decode_row(existing)

                if not same_aggregate(stored, payload):
                    raise RuntimeError(
                        "Conflicting aggregate already exists"
                    )

                return "unchanged"

            enforce_archive_capacity(conn, path)

            conn.execute("""
                INSERT INTO hourly_aggregates (
                    hostname, start_utc, end_utc,
                    payload_json, payload_sha256
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                payload["hostname"],
                payload["start_utc"],
                payload["end_utc"],
                encoded,
                digest,
            ))

    return "inserted"


def archive_from_bundle(
    *,
    bundle,
    archive,
    hostname,
    start,
    now=None,
):
    """Append an hourly summary from a verified stable backup."""

    bundle = Path(bundle)

    end = hour_boundary(start) + timedelta(hours=1)

    with maintenance_lock(bundle.parent):
        verify_bundle(bundle)

        source = bundle / "telemetry.sqlite3"
        before = checksum(source)

        with closing(
            open_database(source, read_only=True)
        ) as conn:
            latest = conn.execute("""
                SELECT MAX(started_at_utc)
                FROM collection_runs
                WHERE hostname = ?
            """, (hostname,)).fetchone()[0]

        if (
            latest is None
            or datetime.fromisoformat(latest) < end
        ):
            raise RuntimeError(
                "Source backup does not extend through hour end"
            )

        payload = build_hour(
            source, hostname, start, now=now
        )

        if checksum(source) != before:
            raise RuntimeError("Backup changed during aggregation")

        payload["source_database_sha256"] = before

        outcome = append_hour(archive, payload)

    return {
        "mode": "REHEARSAL_ONLY",
        "outcome": outcome,
        "hostname": hostname,
        "start_utc": payload["start_utc"],
        "end_utc": payload["end_utc"],
        "source_snapshots": payload["source_snapshots"],
        "source_database_sha256": before,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--source-bundle", type=Path)
    parser.add_argument("--hostname")
    parser.add_argument("--start")

    args = parser.parse_args()

    if args.inspect:
        hours = read_hours(args.archive)

        report = {
            "archive": str(args.archive.resolve()),
            "integrity": "ok",
            "verified_hours": len(hours),
            "hours": [
                {
                    "hostname": hour["hostname"],
                    "start_utc": hour["start_utc"],
                    "end_utc": hour["end_utc"],
                    "source_snapshots": hour["source_snapshots"],
                }
                for hour in hours
            ],
        }

    elif all((
        args.source_bundle,
        args.hostname,
        args.start,
    )):
        report = archive_from_bundle(
            bundle=args.source_bundle,
            archive=args.archive,
            hostname=args.hostname,
            start=args.start,
        )

    else:
        parser.error("Provide --inspect or backup aggregation options")

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
