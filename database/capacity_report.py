"""Read-only telemetry storage capacity reporting."""

import argparse
import json
import shutil

from contextlib import closing
from pathlib import Path

from database.storage import DEFAULT_DB, open_database
from database.migration import schema_version
from database.capacity import (
    MAX_DATABASE_BYTES,
    WARNING_DATABASE_BYTES,
    MIN_FREE_BYTES,
)


def report_capacity(db_path=DEFAULT_DB):
    path = Path(db_path).resolve(strict=True)

    with closing(open_database(path, read_only=True)) as conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        if schema_version(conn) != 2:
            raise RuntimeError("Capacity reporting requires V2")

        page_size = conn.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        pages = conn.execute(
            "PRAGMA page_count"
        ).fetchone()[0]

        free_pages = conn.execute(
            "PRAGMA freelist_count"
        ).fetchone()[0]

    allocated = pages * page_size
    reusable = free_pages * page_size
    occupied = allocated - reusable

    filesystem = shutil.disk_usage(path.parent)
    free = filesystem.free

    backup_required = MIN_FREE_BYTES + MAX_DATABASE_BYTES

    warnings = []
    critical = []

    if allocated >= WARNING_DATABASE_BYTES:
        warnings.append("database_allocation_warning")

    if allocated >= MAX_DATABASE_BYTES:
        warnings.append("database_allocation_limit_reached")

    if allocated > MAX_DATABASE_BYTES:
        critical.append("database_allocation_exceeded")

    if free < MIN_FREE_BYTES:
        critical.append("filesystem_reserve_breached")

    if free < backup_required:
        warnings.append("backup_space_preflight_failed")

    status = (
        "critical" if critical
        else "warning" if warnings
        else "healthy"
    )

    return {
        "database": str(path),
        "status": status,
        "allocated_database_bytes": allocated,
        "occupied_database_bytes": occupied,
        "reusable_database_bytes": reusable,
        "database_limit_bytes": MAX_DATABASE_BYTES,
        "database_warning_bytes": WARNING_DATABASE_BYTES,
        "database_capacity_percent": (
            allocated * 100 / MAX_DATABASE_BYTES
        ),
        "remaining_database_growth_bytes": max(
            0, MAX_DATABASE_BYTES - allocated
        ),
        "filesystem_free_bytes": free,
        "filesystem_reserve_bytes": MIN_FREE_BYTES,
        "filesystem_reserve_satisfied": free >= MIN_FREE_BYTES,
        "backup_required_free_bytes": backup_required,
        "backup_space_preflight_satisfied": (
            free >= backup_required
            and allocated <= MAX_DATABASE_BYTES
        ),
        "warnings": warnings,
        "critical_conditions": critical,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()

    report = report_capacity(args.db)

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
