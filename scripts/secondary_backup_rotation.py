"""Controlled retention of verified aggregate and alert backups."""

import argparse
import json
import os
import re
import shutil
import stat

from datetime import datetime, timedelta
from pathlib import Path

from scripts.backup_aggregate_archive import verify_archive_backup
from scripts.backup_alert_store import verify_bundle as verify_alert_backup
from scripts.maintenance_lock import maintenance_lock


BACKUP_ROOT = Path.home() / "infrastructure_backups"

KEEP_BACKUPS = 7

PREFIXES = {
    "archive": "aggregates",
    "alerts": "alerts",
}

def validate_legacy_protection(category, names):
    """Require explicit, valid legacy alert bundle names."""

    if not isinstance(names, (list, tuple)):
        raise ValueError("Legacy protection must be a list or tuple")

    if category != "alerts" and names:
        raise ValueError("Legacy protection applies only to alerts")

    protected = set()

    for name in names:
        if not isinstance(name, str):
            raise ValueError("Invalid legacy backup name")

        match = re.fullmatch(
            r"alerts_(\d{8}T\d{6}Z)_[a-z0-9_]{8}",
            name,
        )

        if match is None:
            raise ValueError("Invalid legacy backup name")

        datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ")

        if name in protected:
            raise ValueError("Duplicate legacy backup name")

        protected.add(name)

    return protected


def rotate_secondary(
    category,
    *,
    root=None,
    keep=KEEP_BACKUPS,
    apply=False,
    protected_legacy=(),
):
    """Verify all managed backups before permitting rotation."""

    if category not in PREFIXES:
        raise ValueError("Unsupported backup category")

    if type(keep) is not int or keep < 3:
        raise ValueError("At least three backups must be retained")

    if type(apply) is not bool:
        raise ValueError("Invalid rotation mode")

    legacy_names = validate_legacy_protection(
        category, protected_legacy
    )

    root = Path(
        BACKUP_ROOT / category if root is None else root
    )

    info = root.lstat()

    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise RuntimeError("Unsafe backup directory")

    prefix = PREFIXES[category]

    pattern = re.compile(
        rf"{prefix}_(\d{{8}}T\d{{6}}Z)_[a-f0-9]{{32}}"
    )

    verifier = (
        verify_archive_backup
        if category == "archive"
        else verify_alert_backup
    )

    with maintenance_lock(root):
        verified = []
        protected = []
        ignored = []

        for bundle in sorted(root.iterdir()):

            if (
                category == "alerts"
                and bundle.name in legacy_names
            ):
                verifier(bundle)
                protected.append(bundle.name)
                continue

            match = pattern.fullmatch(bundle.name)

            if match is None:
                if bundle.name.startswith(prefix + "_"):
                    raise RuntimeError(
                        f"Unrecognized backup format: {bundle.name}"
                    )

                ignored.append(bundle.name)
                continue

            datetime.strptime(
                match.group(1),
                "%Y%m%dT%H%M%SZ",
            )

            metadata = verifier(bundle)

            created = datetime.fromisoformat(
                metadata["created_at_utc"]
            )

            if created.utcoffset() != timedelta(0):
                raise RuntimeError(
                    "Backup timestamp must be UTC"
                )

            verified.append((created, bundle))

        if set(protected) != legacy_names:
            raise RuntimeError("Configured legacy backup missing")

        verified.sort(
            key=lambda item: (item[0], item[1].name),
            reverse=True,
        )

        retained = [
            bundle for _, bundle in verified[:keep]
        ]

        eligible = [
            bundle for _, bundle in verified[keep:]
        ]

        deleted = []

        if apply:
            for bundle in eligible:
                shutil.rmtree(bundle)
                deleted.append(bundle.name)

        return {
            "category": category,
            "mode": "APPLY" if apply else "DRY_RUN",
            "backup_root": str(root),
            "keep": keep,
            "verified_backups": len(verified),
            "protected_legacy": protected,
            "retained": [
                bundle.name for bundle in retained
            ],
            "eligible_for_removal": [
                bundle.name for bundle in eligible
            ],
            "deleted": deleted,
            "ignored": ignored,
        }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--category",
        choices=tuple(PREFIXES),
        required=True,
    )

    parser.add_argument(
        "--keep",
        type=int,
        default=KEEP_BACKUPS,
    )

    parser.add_argument(
        "--apply",
        action="store_true",
    )

    args = parser.parse_args()

    report = rotate_secondary(
        args.category,
        keep=args.keep,
        apply=args.apply,
        protected_legacy=(
            json.loads(
                os.environ.get(
                    "INFRA_PROTECTED_ALERT_BACKUPS", "[]"
                )
            )
            if args.category == "alerts" else ()
        ),
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
