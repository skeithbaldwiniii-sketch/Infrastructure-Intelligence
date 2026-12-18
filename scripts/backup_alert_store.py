"""Production backup bundles for persistent shadow alert storage."""

import argparse
import hashlib
import json
import os
import stat
import uuid

from datetime import datetime, UTC
from pathlib import Path
from tempfile import TemporaryDirectory

from analytics.alert_backup import verified_copy, inspect_copy
from scripts.maintenance_lock import maintenance_lock


PROJECT_ROOT = Path(__file__).resolve().parents[1]

SOURCE = (
    PROJECT_ROOT / "data" / "alerts" / "alerts.sqlite3"
)

BACKUP_ROOT = (
    Path.home() / "infrastructure_backups" / "alerts"
)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_private(path, content):
    fd = os.open(
        path,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        0o600,
    )

    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def file_digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(
            handle, "sha256"
        ).hexdigest()


def verify_bundle(bundle):
    bundle = Path(bundle).absolute()

    info = bundle.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise RuntimeError("Unsafe backup bundle directory")

    expected_files = {
        "alerts.sqlite3",
        "verification.json",
        "SHA256SUMS",
    }

    if {item.name for item in bundle.iterdir()} != expected_files:
        raise RuntimeError("Unexpected backup bundle contents")

    for name in expected_files:
        info = (bundle / name).lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise RuntimeError("Unsafe backup bundle file")

    database = bundle / "alerts.sqlite3"

    metadata = json.loads(
        (bundle / "verification.json").read_text()
    )

    actual = file_digest(database)

    if (
        metadata["sha256"] != actual
        or metadata["size_bytes"] != database.stat().st_size
        or metadata["status"] != "verified"
        or metadata["integrity"] != "ok"
    ):
        raise RuntimeError("Backup metadata mismatch")

    if (
        (bundle / "SHA256SUMS").read_text()
        != f"{actual}  alerts.sqlite3\n"
    ):
        raise RuntimeError("Backup checksum mismatch")

    inspection = inspect_copy(database)

    if (
        inspection["summary"] != metadata["summary"]
        or inspection["logical_sha256"]
        != metadata["logical_sha256"]
    ):
        raise RuntimeError("Backup logical verification failed")

    return metadata


def create_backup(*, source=None, backup_root=None):
    source = Path(
        SOURCE if source is None else source
    ).absolute()

    root = Path(
        BACKUP_ROOT if backup_root is None else backup_root
    ).absolute()

    root.mkdir(mode=0o700, parents=True, exist_ok=True)

    if root == source.parent:
        raise ValueError("Backup and source directories must differ")

    with maintenance_lock(root):
        timestamp = datetime.now(UTC)

        name = (
            "alerts_"
            + timestamp.strftime("%Y%m%dT%H%M%SZ")
            + "_"
            + uuid.uuid4().hex
        )

        destination = root / name

        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)

        with TemporaryDirectory(
            prefix=".pending_",
            dir=root,
        ) as directory:
            staging = Path(directory) / name
            staging.mkdir(mode=0o700)

            report = verified_copy(
                source,
                staging / "alerts.sqlite3",
            )

            report["created_at_utc"] = timestamp.isoformat()

            report["destination"] = str(
                destination / "alerts.sqlite3"
            )

            write_private(
                staging / "verification.json",
                json.dumps(report, indent=4, allow_nan=False)
                + "\n",
            )

            write_private(
                staging / "SHA256SUMS",
                f"{report['sha256']}  alerts.sqlite3\n",
            )

            verify_bundle(staging)
            sync_directory(staging)

            staging.rename(destination)
            sync_directory(root)

        result = verify_bundle(destination)

    return {
        **result,
        "backup_directory": str(destination),
        "backups_deleted": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    actions = parser.add_mutually_exclusive_group(
        required=True
    )

    actions.add_argument("--create", action="store_true")
    actions.add_argument("--verify", type=Path)

    args = parser.parse_args()

    if args.create:
        report = create_backup()
    else:
        report = verify_bundle(args.verify)

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
