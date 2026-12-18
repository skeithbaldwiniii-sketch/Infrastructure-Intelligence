"""Coordinated production publication of historical aggregates."""

import socket
import argparse
import json
import os

from contextlib import closing
from datetime import datetime, timedelta, UTC
from pathlib import Path

from analytics.aggregation import hour_boundary
from database.storage import DEFAULT_DB, open_database
from scripts.aggregate_archive import read_hours
from scripts.maintenance_lock import maintenance_lock
from scripts.publish_aggregate_window import publish_window


SOURCE_DB = DEFAULT_DB
ARCHIVE_ROOT = DEFAULT_DB.parent / "archive"
HOSTNAME = socket.gethostname()

PUBLICATION_GRACE = timedelta(minutes=5)


def check_archive_files(root, archive):
    """Reject unexpected files requiring recovery or review."""

    if list(root.glob(".aggregate_window_*")):
        raise RuntimeError(
            "Unresolved archive staging directory"
        )

    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(archive) + suffix)

        if sidecar.exists() or sidecar.is_symlink():
            raise RuntimeError(
                "Archive sidecar requires recovery review"
            )

    if archive.is_symlink():
        raise RuntimeError("Unsafe archive path")

    if archive.exists():
        info = archive.stat()

        if (
            not archive.is_file()
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise RuntimeError("Unsafe archive file")


def earliest_source_hour(source):
    with closing(
        open_database(source, read_only=True)
    ) as conn:

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        earliest = conn.execute("""
            SELECT MIN(started_at_utc)
            FROM collection_runs
            WHERE hostname = ?
        """, (HOSTNAME,)).fetchone()[0]

    if earliest is None:
        raise RuntimeError("No production observations")

    return datetime.fromisoformat(earliest).replace(
        minute=0,
        second=0,
        microsecond=0,
    )


def verify_archive_sequence(hours):
    """Require one continuous sequence of verified hourly records."""

    previous = None

    for payload in hours:
        if payload["hostname"] != HOSTNAME:
            raise RuntimeError("Unexpected archive hostname")

        if "window_provenance" not in payload:
            raise RuntimeError("Missing logical provenance")

        start = datetime.fromisoformat(
            payload["start_utc"]
        )

        if previous is not None and start != previous:
            raise RuntimeError("Nonconsecutive archive history")

        previous = datetime.fromisoformat(
            payload["end_utc"]
        )

    return previous


def publish_production_hour(
    *,
    start,
    initialize=False,
    now=None,
):
    first = hour_boundary(start)
    last = first + timedelta(hours=1)

    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    if now < last + PUBLICATION_GRACE:
        raise RuntimeError(
            "Publication grace period has not elapsed"
        )

    source = Path(SOURCE_DB)
    root = Path(ARCHIVE_ROOT)
    archive = root / "aggregates.sqlite3"

    if (
        source.is_symlink()
        or not source.is_file()
        or source.stat().st_nlink != 1
    ):
        raise RuntimeError("Unsafe production source")

    with maintenance_lock(root):
        check_archive_files(root, archive)

        if initialize:
            if archive.exists():
                raise FileExistsError(archive)

            if first != earliest_source_hour(source):
                raise RuntimeError(
                    "Initialization must begin with earliest source hour"
                )

        else:
            if not archive.exists():
                raise RuntimeError(
                    "Production archive requires explicit initialization"
                )

            hours = read_hours(archive)

            if not hours:
                raise RuntimeError("Production archive is empty")

            next_hour = verify_archive_sequence(hours)

            existing = {
                payload["start_utc"]
                for payload in hours
            }

            if (
                first.isoformat() not in existing
                and first != next_hour
            ):
                raise RuntimeError(
                    "Publication would break archive sequence"
                )

        report = publish_window(
            source=source,
            archive=archive,
            hostname=HOSTNAME,
            start=first.isoformat(),
            initialize=initialize,
            now=now,
        )

        check_archive_files(root, archive)

        verified = read_hours(archive)

        verify_archive_sequence(verified)

        if first.isoformat() not in {
            payload["start_utc"]
            for payload in verified
        }:
            raise RuntimeError(
                "Published hour missing from archive"
            )

    return {
        **report,
        "mode": "PRODUCTION_ARCHIVE",
        "verified_hours": len(verified),
        "archived_snapshots": sum(
            payload["source_snapshots"]
            for payload in verified
        ),
        "publication_grace_seconds": (
            PUBLICATION_GRACE.total_seconds()
        ),
        "raw_data_deleted": False,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--start", required=True)
    parser.add_argument("--initialize", action="store_true")

    args = parser.parse_args()

    report = publish_production_hour(
        start=args.start,
        initialize=args.initialize,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
