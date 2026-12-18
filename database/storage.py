"""Transactional storage for infrastructure telemetry."""

import argparse
import json
import math
import sqlite3

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "data" / "telemetry.sqlite3"
SCHEMA_FILE = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1

COLUMNS = (
    "schema_version",
    "timestamp_utc",
    "hostname",
    "cpu_percent",
    "cpu_logical_cores",
    "memory_total_bytes",
    "memory_available_bytes",
    "memory_used_bytes",
    "memory_percent",
    "swap_total_bytes",
    "swap_used_bytes",
    "swap_percent",
    "disk_mountpoint",
    "disk_total_bytes",
    "disk_used_bytes",
    "disk_free_bytes",
    "disk_percent",
    "uptime_seconds",
)

TEXT_COLUMNS = {
    "timestamp_utc",
    "hostname",
    "disk_mountpoint",
}

PERCENT_COLUMNS = {
    "cpu_percent",
    "memory_percent",
    "swap_percent",
    "disk_percent",
}


def check_schema_version(connection):
    version = connection.execute(
        "PRAGMA user_version"
    ).fetchone()[0]

    if version != SCHEMA_VERSION:
        raise RuntimeError(
            f"Unsupported database schema: {version}"
        )


def initialize_database(db_path=DEFAULT_DB):
    """Explicitly initialize a new telemetry database."""

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")

            version = connection.execute(
                "PRAGMA user_version"
            ).fetchone()[0]

            if version == SCHEMA_VERSION:
                connection.execute(
                    "SELECT * FROM system_metrics LIMIT 0"
                )
                return db_path

            if version != 0:
                raise RuntimeError(
                    f"Unsupported database schema: {version}"
                )

            existing = connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE name NOT LIKE 'sqlite_%'
                """
            ).fetchall()

            if existing:
                raise RuntimeError(
                    "Refusing to initialize a nonempty database"
                )

            connection.execute(
                SCHEMA_FILE.read_text(encoding="utf-8")
            )

            connection.execute(
                f"PRAGMA user_version = {SCHEMA_VERSION}"
            )

    return db_path


def open_database(db_path, read_only=False):
    """Open an existing database without silently creating one."""

    path = Path(db_path).resolve()
    mode = "ro" if read_only else "rw"

    return sqlite3.connect(
        f"{path.as_uri()}?mode={mode}",
        uri=True,
        timeout=5.0,
    )


def validate_metrics(metrics):
    """Validate and normalize a collector observation."""

    expected = set(COLUMNS)
    received = set(metrics)

    if received != expected:
        raise ValueError(
            f"Missing fields: {expected - received}; "
            f"Unexpected fields: {received - expected}"
        )

    result = dict(metrics)

    for column in COLUMNS:
        value = result[column]

        if column in TEXT_COLUMNS:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid text: {column}")

        elif column in PERCENT_COLUMNS:
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or not 0 <= value <= 100
            ):
                raise ValueError(f"Invalid percentage: {column}")

        elif type(value) is not int or value < 0:
            raise ValueError(f"Invalid integer: {column}")

    timestamp = datetime.fromisoformat(
        result["timestamp_utc"]
    )

    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must be UTC")

    result["timestamp_utc"] = timestamp.isoformat(
        timespec="microseconds"
    )

    if result["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Unsupported observation schema")

    return result


def insert_system_metrics(metrics, db_path=DEFAULT_DB):
    """Validate and insert one observation atomically."""

    metrics = validate_metrics(metrics)

    columns = ", ".join(COLUMNS)
    placeholders = ", ".join("?" for _ in COLUMNS)

    values = tuple(metrics[column] for column in COLUMNS)

    with closing(open_database(db_path)) as connection:
        check_schema_version(connection)

        with connection:
            connection.execute(
                f"""
                INSERT INTO system_metrics ({columns})
                VALUES ({placeholders})
                """,
                values,
            )


def database_summary(db_path=DEFAULT_DB):
    """Return database metadata without modifying the database."""

    with closing(
        open_database(db_path, read_only=True)
    ) as connection:
        check_schema_version(connection)

        row = connection.execute(
            """
            SELECT
                COUNT(*),
                COUNT(DISTINCT hostname),
                MIN(timestamp_utc),
                MAX(timestamp_utc)
            FROM system_metrics
            """
        ).fetchone()

        integrity = connection.execute(
            "PRAGMA quick_check"
        ).fetchall()

    return {
        "database": str(Path(db_path).resolve()),
        "schema_version": SCHEMA_VERSION,
        "observations": row[0],
        "unique_hosts": row[1],
        "earliest_timestamp": row[2],
        "latest_timestamp": row[3],
        "integrity": [item[0] for item in integrity],
        "file_size_bytes": Path(db_path).stat().st_size,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Infrastructure telemetry storage"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
    )

    parser.add_argument(
        "action",
        choices=("init", "record", "summary"),
    )

    args = parser.parse_args()

    if args.action == "init":
        path = initialize_database(args.db)
        print(f"Database initialized: {path}")

    elif args.action == "record":
        from collectors.system_metrics import (
            collect_system_metrics,
        )

        metrics = collect_system_metrics()
        insert_system_metrics(metrics, args.db)

        print(json.dumps(metrics, indent=4, allow_nan=False))
        print("Observation successfully recorded.")

    elif args.action == "summary":
        print(json.dumps(
            database_summary(args.db),
            indent=4,
        ))


if __name__ == "__main__":
    main()
