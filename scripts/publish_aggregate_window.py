"""Publish verified historical aggregates from bounded extracts."""

import argparse
import json
import os

from datetime import datetime, UTC
from pathlib import Path
from tempfile import TemporaryDirectory

from database.storage import DEFAULT_DB
from database.archive_capacity import check_archive_space

from scripts.aggregate_archive import (
    append_hour,
    validate_payload,
)
from scripts.extract_aggregate_window import extract_hour
from scripts.rehearse_backup import checksum
from scripts.rehearse_aggregate_archive import (
    build_hour,
    write_archive,
)


def initialize_archive_atomic(archive, staging, payload):
    """Publish a verified archive without overwriting a destination."""

    archive = Path(archive)
    staging = Path(staging)

    write_archive(staging, payload)

    with staging.open("rb") as handle:
        os.fsync(handle.fileno())

    # Atomic publication on the same filesystem.
    # An existing destination causes FileExistsError.
    os.link(staging, archive)

    staging.unlink()

    fd = os.open(
        archive.parent,
        os.O_RDONLY | os.O_DIRECTORY,
    )

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_window(
    *,
    source,
    archive,
    hostname,
    start,
    initialize=False,
    now=None,
):
    """Extract, aggregate, verify and publish one closed hour."""

    source = Path(source).resolve(strict=True)
    archive = Path(archive)

    if archive.resolve() in (
        source,
        DEFAULT_DB.resolve(),
    ):
        raise ValueError("Unsafe archive destination")

    if archive.is_symlink():
        raise RuntimeError("Unsafe archive path")

    if initialize:
        if archive.exists():
            raise FileExistsError(archive)
    elif not archive.is_file():
        raise FileNotFoundError(archive)

    now = now if now is not None else datetime.now(UTC)

    check_archive_space(archive)

    with TemporaryDirectory(
        prefix=".aggregate_window_",
        dir=archive.parent,
    ) as temporary:

        extract = Path(temporary) / "window.sqlite3"

        extraction = extract_hour(
            source=source,
            destination=extract,
            hostname=hostname,
            start=start,
            now=now,
        )

        physical_digest = extraction["extract_sha256"]

        if checksum(extract) != physical_digest:
            raise RuntimeError("Extract checksum mismatch")

        payload = build_hour(
            extract,
            hostname,
            start,
            now=now,
        )

        if checksum(extract) != physical_digest:
            raise RuntimeError(
                "Extract changed during aggregation"
            )

        payload["source_database_sha256"] = physical_digest
        payload["window_provenance"] = extraction[
            "window_provenance"
        ]

        validate_payload(payload)

        if initialize:
            initialize_archive_atomic(
                archive,
                Path(temporary) / "staged_archive.sqlite3",
                payload,
            )
            outcome = "initialized"
        else:
            outcome = append_hour(archive, payload)

    return {
        "mode": "REHEARSAL_ONLY",
        "status": "verified",
        "outcome": outcome,
        "archive": str(archive.resolve()),
        "hostname": hostname,
        "start_utc": payload["start_utc"],
        "end_utc": payload["end_utc"],
        "source_snapshots": payload["source_snapshots"],
        "source_window_sha256": payload[
            "window_provenance"
        ]["source_window_sha256"],
        "extract_sha256": physical_digest,
        "extract_size_bytes": extraction["extract_size_bytes"],
        "categories": sorted(payload["categories"]),
        "source_access": "read_only",
        "temporary_extract_removed": True,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--source", type=Path, default=DEFAULT_DB
    )
    parser.add_argument(
        "--archive", type=Path, required=True
    )
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--initialize", action="store_true")

    args = parser.parse_args()

    report = publish_window(
        source=args.source,
        archive=args.archive,
        hostname=args.hostname,
        start=args.start,
        initialize=args.initialize,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
