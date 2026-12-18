"""Storage capacity safeguards for telemetry writes."""

import shutil
from pathlib import Path


GIB = 1024 ** 3

MAX_DATABASE_BYTES = 2 * GIB
WARNING_DATABASE_BYTES = 3 * GIB // 2
MIN_FREE_BYTES = 4 * GIB


class CapacityError(RuntimeError):
    """Telemetry storage capacity threshold exceeded."""


def enforce_write_capacity(
    connection,
    db_path,
    *,
    max_db_bytes=MAX_DATABASE_BYTES,
    min_free_bytes=MIN_FREE_BYTES,
):
    """Check available capacity and enforce SQLite page limits."""

    if type(max_db_bytes) is not int or max_db_bytes <= 0:
        raise ValueError("Invalid database capacity limit")

    if type(min_free_bytes) is not int or min_free_bytes < 0:
        raise ValueError("Invalid free space threshold")

    directory = Path(db_path).resolve().parent

    free_bytes = shutil.disk_usage(directory).free

    if free_bytes < min_free_bytes:
        raise CapacityError(
            f"Insufficient filesystem free space: "
            f"{free_bytes} bytes available"
        )

    page_size = connection.execute(
        "PRAGMA page_size"
    ).fetchone()[0]

    page_count = connection.execute(
        "PRAGMA page_count"
    ).fetchone()[0]

    maximum_pages = max_db_bytes // page_size

    if maximum_pages < page_count:
        raise CapacityError(
            "Database already exceeds configured capacity"
        )

    effective_limit = connection.execute(
        f"PRAGMA max_page_count = {maximum_pages}"
    ).fetchone()[0]

    if effective_limit != maximum_pages:
        raise CapacityError(
            "Unable to enforce database page limit"
        )

    return {
        "page_size": page_size,
        "page_count": page_count,
        "maximum_pages": maximum_pages,
        "allocated_bytes": page_count * page_size,
        "free_filesystem_bytes": free_bytes,
        "warning": (
            page_count * page_size >= WARNING_DATABASE_BYTES
        ),
    }
