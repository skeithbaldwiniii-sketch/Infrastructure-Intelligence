"""Controlled rotation of verified rolling telemetry backups."""

import argparse
import json
import os
import re
import shutil

from datetime import datetime, timedelta
from pathlib import Path

from database.inspection import inspect_database
from scripts.production_backup import BACKUP_ROOT
from scripts.rehearse_backup import checksum


KEEP_BACKUPS = 3

BUNDLE_PATTERN = re.compile(
    r"telemetry_\d{8}T\d{6}Z_[a-f0-9]{32}"
)

EXPECTED_FILES = {
    "telemetry.sqlite3",
    "SHA256SUMS",
    "verification.json",
}


def verify_bundle(bundle):
    """Reject incomplete, corrupt or unexpected backup bundles."""

    if (
        bundle.is_symlink()
        or not bundle.is_dir()
        or bundle.stat().st_uid != os.getuid()
        or bundle.stat().st_mode & 0o077
    ):
        raise RuntimeError(f"Unsafe backup directory: {bundle}")

    if {path.name for path in bundle.iterdir()} != EXPECTED_FILES:
        raise RuntimeError(f"Unexpected backup contents: {bundle}")

    for name in EXPECTED_FILES:
        path = bundle / name

        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_nlink != 1
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise RuntimeError(f"Unsafe backup file: {path}")

    database = bundle / "telemetry.sqlite3"

    digest = checksum(database)

    manifest = (bundle / "SHA256SUMS").read_text()

    if manifest != f"{digest}  telemetry.sqlite3\n":
        raise RuntimeError(f"Backup checksum mismatch: {bundle}")

    metadata = json.loads(
        (bundle / "verification.json").read_text()
    )

    if (
        metadata["status"] != "verified"
        or metadata["sha256"] != digest
        or Path(metadata["backup_directory"]).resolve()
        != bundle.resolve()
    ):
        raise RuntimeError(f"Invalid backup metadata: {bundle}")

    created = datetime.fromisoformat(
        metadata["created_at_utc"]
    )

    if created.utcoffset() != timedelta(0):
        raise RuntimeError("Backup timestamp must be UTC")

    report = inspect_database(database)

    if (
        report["schema_version"] != 2
        or report["integrity"] != "ok"
        or report["foreign_key_check"] != "ok"
        or report["snapshot_consistency"] != "ok"
    ):
        raise RuntimeError(f"Backup integrity failure: {bundle}")

    return created


def rotate_backups(
    backup_root=BACKUP_ROOT,
    *,
    keep=KEEP_BACKUPS,
    apply=False,
):
    """Verify all managed bundles before planning any deletion."""

    if type(keep) is not int or keep < 3:
        raise ValueError("At least three backups must be retained")

    root = Path(backup_root)

    if (
        root.is_symlink()
        or not root.is_dir()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise RuntimeError("Unsafe rolling backup directory")

    verified = []
    ignored = []

    for bundle in root.iterdir():
        if not BUNDLE_PATTERN.fullmatch(bundle.name):
            ignored.append(bundle.name)
            continue

        created = verify_bundle(bundle)
        verified.append((created, bundle))

    verified.sort(
        key=lambda item: (item[0], item[1].name),
        reverse=True,
    )

    retained = [bundle for _, bundle in verified[:keep]]
    eligible = [bundle for _, bundle in verified[keep:]]

    deleted = []

    if apply:
        for bundle in eligible:
            shutil.rmtree(bundle)
            deleted.append(bundle.name)

    return {
        "mode": "APPLY" if apply else "DRY_RUN",
        "backup_root": str(root),
        "keep": keep,
        "verified_backups": len(verified),
        "retained": [bundle.name for bundle in retained],
        "eligible_for_removal": [
            bundle.name for bundle in eligible
        ],
        "deleted": deleted,
        "ignored": sorted(ignored),
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--keep", type=int, default=KEEP_BACKUPS)
    parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    from scripts.maintenance_lock import maintenance_lock

    with maintenance_lock(BACKUP_ROOT):
        report = rotate_backups(
            keep=args.keep,
            apply=args.apply,
        )

    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
