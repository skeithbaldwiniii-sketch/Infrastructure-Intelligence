"""Storage capacity safeguards for the historical aggregate archive."""

import shutil

from pathlib import Path


ARCHIVE_MAX_BYTES = 512 * 1024**2
ARCHIVE_WARNING_BYTES = 384 * 1024**2
MIN_FREE_BYTES = 4 * 1024**3


def check_archive_space(path):
    free = shutil.disk_usage(Path(path).parent).free

    if free < MIN_FREE_BYTES:
        raise RuntimeError(
            "Insufficient filesystem reserve for archive operations"
        )

    return free


def enforce_archive_capacity(conn, path):
    free = check_archive_space(path)

    page_size = conn.execute(
        "PRAGMA page_size"
    ).fetchone()[0]

    page_count = conn.execute(
        "PRAGMA page_count"
    ).fetchone()[0]

    allocated = page_size * page_count

    if allocated > ARCHIVE_MAX_BYTES:
        raise RuntimeError("Archive capacity exceeded")

    max_pages = ARCHIVE_MAX_BYTES // page_size

    if max_pages < 1:
        raise RuntimeError("Invalid archive capacity limit")

    effective_limit = conn.execute(
        f"PRAGMA max_page_count = {max_pages}"
    ).fetchone()[0]

    if effective_limit != max_pages:
        raise RuntimeError("Unable to enforce archive capacity")

    return {
        "allocated_bytes": allocated,
        "maximum_bytes": ARCHIVE_MAX_BYTES,
        "warning_bytes": ARCHIVE_WARNING_BYTES,
        "capacity_warning": (
            allocated >= ARCHIVE_WARNING_BYTES
        ),
        "filesystem_free_bytes": free,
        "filesystem_reserve_bytes": MIN_FREE_BYTES,
    }
