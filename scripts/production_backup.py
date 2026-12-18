"""Create verified online backups of production telemetry."""

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
import time

from contextlib import closing
from datetime import datetime, UTC
from pathlib import Path
from uuid import uuid4

from database.storage import DEFAULT_DB, open_database
from database.inspection import inspect_database
from database.capacity import (
    MIN_FREE_BYTES,
    MAX_DATABASE_BYTES,
    CapacityError,
)
from scripts.rehearse_backup import checksum


BACKUP_ROOT = Path.home() / "infrastructure_backups" / "rolling"


def copy_online(source, destination):
    """Use SQLite's online backup API with bounded execution."""

    deadline = time.monotonic() + 120

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("Online backup exceeded time limit")

    with closing(
        open_database(source, read_only=True)
    ) as original:

        version = original.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        if version != 2:
            raise RuntimeError("Production backup requires V2")

        destination.touch(mode=0o600, exist_ok=False)

        with closing(
            sqlite3.connect(destination, timeout=5)
        ) as backup:

            original.backup(
                backup,
                pages=256,
                progress=progress,
                sleep=0.05,
            )


def sync_path(path):
    with closing(os.fdopen(
        os.open(path, os.O_RDONLY), "rb"
    )) as handle:
        os.fsync(handle.fileno())


def create_backup(
    source=DEFAULT_DB,
    backup_root=BACKUP_ROOT,
):
    """Publish a verified backup without replacing existing copies."""

    source = Path(source).resolve(strict=True)
    root = Path(backup_root)

    root.mkdir(mode=0o700, exist_ok=True)

    if (
        root.is_symlink()
        or not root.is_dir()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise RuntimeError("Backup directory must be private")

    free = shutil.disk_usage(root).free

    if free < MIN_FREE_BYTES + MAX_DATABASE_BYTES:
        raise CapacityError(
            "Insufficient space for backup and filesystem reserve"
        )

    if source.stat().st_size > MAX_DATABASE_BYTES:
        raise CapacityError("Source database exceeds capacity limit")

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    bundle = root / (
        f"telemetry_{timestamp}_{uuid4().hex}"
    )

    stage = Path(tempfile.mkdtemp(
        prefix=".pending_",
        dir=root,
    ))

    try:
        destination = stage / "telemetry.sqlite3"

        copy_online(source, destination)

        inspection = inspect_database(destination)

        if (
            inspection["schema_version"] != 2
            or inspection["integrity"] != "ok"
            or inspection["foreign_key_check"] != "ok"
            or inspection["snapshot_consistency"] != "ok"
        ):
            raise RuntimeError("Backup verification failed")

        digest = checksum(destination)

        manifest = stage / "SHA256SUMS"

        manifest.write_text(
            f"{digest}  telemetry.sqlite3\n"
        )

        manifest.chmod(0o600)

        inspection["database"] = str(
            bundle / "telemetry.sqlite3"
        )

        report = {
            "status": "verified",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "source": str(source),
            "backup_directory": str(bundle),
            "sha256": digest,
            "verification": inspection,
        }

        metadata = stage / "verification.json"

        metadata.write_text(
            json.dumps(report, indent=4)
        )

        metadata.chmod(0o600)

        for path in (destination, manifest, metadata):
            sync_path(path)

        directory_fd = os.open(stage, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        stage.rename(bundle)

        root_fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(root_fd)
        finally:
            os.close(root_fd)

        return report

    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--create",
        action="store_true",
        required=True,
        help="Create a verified production backup",
    )

    parser.parse_args()

    from scripts.maintenance_lock import maintenance_lock

    with maintenance_lock(BACKUP_ROOT):
        report = create_backup()

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
