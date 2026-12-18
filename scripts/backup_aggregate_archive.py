"""Verified backups of the permanent historical aggregate archive."""

import argparse
import json
import os
import shutil

from contextlib import closing
from datetime import datetime, date, time, timedelta, UTC
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from database.archive_capacity import check_archive_space
from database.storage import open_database
from scripts import production_archive
from scripts.aggregate_archive import read_hours
from scripts.archive_daily import read_day
from scripts.maintenance_lock import maintenance_lock
from scripts.rehearse_backup import checksum


BACKUP_ROOT = Path.home() / "infrastructure_backups" / "archive"

DATABASE_NAME = "aggregates.sqlite3"
MANIFEST_NAME = "verification.json"


def sync_path(path):
    fd = os.open(path, os.O_RDONLY)

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect_archive_file(path):
    """Verify hourly records and any persisted daily rollups."""

    path = Path(path)

    hours = read_hours(path)

    if not hours:
        raise RuntimeError("Aggregate archive is empty")

    production_archive.verify_archive_sequence(hours)

    with closing(
        open_database(path, read_only=True)
    ) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        has_daily = conn.execute("""
            SELECT 1 FROM sqlite_schema
            WHERE type = 'table'
              AND name = 'daily_aggregates'
        """).fetchone()

        daily_keys = (
            conn.execute("""
                SELECT hostname, date_utc
                FROM daily_aggregates
                ORDER BY hostname, date_utc
            """).fetchall()
            if has_daily else []
        )

    for hostname, day in daily_keys:
        closed = datetime.combine(
            date.fromisoformat(day),
            time.min,
            tzinfo=UTC,
        ) + timedelta(days=1)

        read_day(path, hostname, day, now=closed)

    return {
        "integrity": "ok",
        "verified_hours": len(hours),
        "verified_days": len(daily_keys),
        "archived_snapshots": sum(
            hour["source_snapshots"] for hour in hours
        ),
        "first_hour_utc": hours[0]["start_utc"],
        "last_hour_end_utc": hours[-1]["end_utc"],
    }


def require_private_file(path):
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Unsafe backup file")

    info = path.stat()

    if (
        info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise RuntimeError("Unsafe backup file permissions")


def verify_archive_backup(bundle):
    """Verify a complete archive backup bundle."""

    bundle = Path(bundle)

    if bundle.is_symlink() or not bundle.is_dir():
        raise RuntimeError("Unsafe backup directory")

    info = bundle.stat()

    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("Unsafe backup directory permissions")

    if {path.name for path in bundle.iterdir()} != {
        DATABASE_NAME, MANIFEST_NAME
    }:
        raise RuntimeError("Unexpected backup bundle contents")

    database = bundle / DATABASE_NAME
    manifest = bundle / MANIFEST_NAME

    require_private_file(database)
    require_private_file(manifest)

    metadata = json.loads(manifest.read_text())

    if metadata.get("status") != "verified":
        raise RuntimeError("Invalid backup verification status")

    if checksum(database) != metadata["sha256"]:
        raise RuntimeError("Archive backup checksum mismatch")

    inspection = inspect_archive_file(database)

    if inspection != metadata["inspection"]:
        raise RuntimeError("Archive backup metadata mismatch")

    return {
        **metadata,
        "backup_directory": str(bundle.resolve()),
    }


def create_archive_backup(
    *,
    archive_root=None,
    backup_root=None,
):
    """Copy a stable archive under coordinated maintenance locks."""

    archive_root = Path(
        archive_root if archive_root is not None
        else production_archive.ARCHIVE_ROOT
    )

    backup_root = Path(
        backup_root if backup_root is not None
        else BACKUP_ROOT
    )

    source = archive_root / DATABASE_NAME

    with maintenance_lock(archive_root):
        production_archive.check_archive_files(
            archive_root, source
        )

        if not source.is_file():
            raise FileNotFoundError(source)

        with maintenance_lock(backup_root):
            check_archive_space(backup_root / DATABASE_NAME)

            timestamp = datetime.now(UTC)

            name = (
                "aggregates_"
                + timestamp.strftime("%Y%m%dT%H%M%SZ")
                + "_"
                + uuid4().hex
            )

            final = backup_root / name

            stage = Path(
                mkdtemp(prefix=".pending_", dir=backup_root)
            )

            try:
                before = checksum(source)

                copied = stage / DATABASE_NAME
                copied.touch(mode=0o600, exist_ok=False)

                shutil.copyfile(source, copied)

                if (
                    checksum(copied) != before
                    or checksum(source) != before
                ):
                    raise RuntimeError(
                        "Archive changed during backup"
                    )

                inspection = inspect_archive_file(copied)

                metadata = {
                    "status": "verified",
                    "created_at_utc": timestamp.isoformat(),
                    "sha256": before,
                    "size_bytes": copied.stat().st_size,
                    "inspection": inspection,
                }

                manifest = stage / MANIFEST_NAME
                manifest.touch(mode=0o600, exist_ok=False)

                manifest.write_text(
                    json.dumps(metadata, indent=4) + "\n"
                )

                verify_archive_backup(stage)

                sync_path(copied)
                sync_path(manifest)
                sync_path(stage)

                if final.exists() or final.is_symlink():
                    raise FileExistsError(final)

                stage.rename(final)

                sync_path(backup_root)

                return {
                    **metadata,
                    "backup_directory": str(final.resolve()),
                }

            finally:
                if stage.exists():
                    shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser()

    actions = parser.add_mutually_exclusive_group(required=True)

    actions.add_argument("--create", action="store_true")
    actions.add_argument("--verify", type=Path)

    args = parser.parse_args()

    if args.create:
        report = create_archive_backup()
    else:
        report = verify_archive_backup(args.verify)

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
