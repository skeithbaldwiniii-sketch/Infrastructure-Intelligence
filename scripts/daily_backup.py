"""Coordinated production backup maintenance."""

import argparse
import json

from database.storage import DEFAULT_DB
from scripts.production_backup import (
    BACKUP_ROOT,
    create_backup,
)
from scripts.backup_rotation import rotate_backups
from scripts.maintenance_lock import maintenance_lock


def run_maintenance(
    *,
    source=DEFAULT_DB,
    backup_root=BACKUP_ROOT,
    rotate=False,
):
    with maintenance_lock(backup_root):

        backup = create_backup(source, backup_root)

        rotation = rotate_backups(
            backup_root,
            apply=rotate,
        )

    return {
        "status": "complete",
        "backup": backup,
        "rotation": rotation,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--rotate",
        action="store_true",
        help="Authorize deletion of expired rolling backups",
    )

    args = parser.parse_args()

    report = run_maintenance(rotate=args.rotate)

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
