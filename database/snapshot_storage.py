"""Transactional storage of unified telemetry snapshots."""

import argparse
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from database.capacity import enforce_write_capacity
from database.measurement_validation import validate_system_measurements
from database.diagnostic_validation import validate_host_health, validate_network
from database.storage import DEFAULT_DB, open_database
from database.migration import (
    schema_version,
    verify_integrity,
)


COLLECTOR_NAMES = {
    "system",
    "host_health",
    "network",
}

DATABASE_VERSION = 2


def require(condition, message):
    if not condition:
        raise ValueError(message)


def utc_timestamp(value):
    """Validate and normalize a UTC timestamp."""

    require(
        isinstance(value, str),
        "Timestamp must be a string",
    )

    parsed = datetime.fromisoformat(value)

    require(
        parsed.utcoffset() == timedelta(0),
        "Timestamp must be UTC",
    )

    return parsed.isoformat(timespec="microseconds")


def valid_duration(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and value >= 0
    )


def encode_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def validate_snapshot(snapshot):
    """Validate the snapshot envelope and collector results."""

    require(
        isinstance(snapshot, dict),
        "Snapshot must be a dictionary",
    )

    require(
        type(snapshot.get("schema_version")) is int
        and snapshot["schema_version"] == 1,
        "Unsupported snapshot schema",
    )

    identifier = snapshot.get("snapshot_id")

    require(
        isinstance(identifier, str),
        "Invalid snapshot identifier",
    )

    parsed_id = UUID(identifier)

    require(
        parsed_id.version == 4
        and str(parsed_id) == identifier,
        "Expected canonical UUID4",
    )

    hostname = snapshot.get("hostname")

    require(
        isinstance(hostname, str) and hostname.strip(),
        "Invalid hostname",
    )

    started = utc_timestamp(
        snapshot.get("started_at_utc")
    )

    completed = utc_timestamp(
        snapshot.get("completed_at_utc")
    )

    require(
        completed >= started,
        "Invalid snapshot timestamp order",
    )

    require(
        valid_duration(snapshot.get("duration_seconds")),
        "Invalid snapshot duration",
    )

    collectors = snapshot.get("collectors")

    require(
        isinstance(collectors, dict)
        and set(collectors) == COLLECTOR_NAMES,
        "Unexpected collector set",
    )

    successful = 0

    for name, result in collectors.items():
        require(
            isinstance(result, dict),
            f"Invalid collector result: {name}",
        )

        require(
            set(result) == {
                "status",
                "data",
                "error",
                "duration_seconds",
            },
            f"Invalid collector envelope: {name}",
        )

        require(
            valid_duration(result["duration_seconds"]),
            f"Invalid collector duration: {name}",
        )

        if result["status"] == "collected":
            data = result["data"]

            require(
                isinstance(data, dict)
                and result["error"] is None,
                f"Invalid collected result: {name}",
            )

            require(
                data.get("hostname") == hostname,
                f"Collector hostname mismatch: {name}",
            )

            require(
                type(data.get("schema_version")) is int
                and data["schema_version"] == 1,
                f"Invalid collector schema: {name}",
            )

            utc_timestamp(data.get("timestamp_utc"))

            if name == "system":
                validate_system_measurements(data)
            elif name == "host_health":
                validate_host_health(data)
            elif name == "network":
                validate_network(data)

            successful += 1

        elif result["status"] == "failed":
            error = result["error"]

            require(
                result["data"] is None
                and isinstance(error, dict)
                and isinstance(error.get("type"), str)
                and isinstance(error.get("message"), str),
                f"Invalid failed result: {name}",
            )

        else:
            raise ValueError(
                f"Unknown collector status: {name}"
            )

    total = len(collectors)
    failed = total - successful

    expected_summary = {
        "total": total,
        "successful": successful,
        "failed": failed,
    }

    summary = snapshot.get("collection_summary")

    require(
        isinstance(summary, dict)
        and all(type(v) is int for v in summary.values())
        and summary == expected_summary,
        "Collection summary does not match results",
    )

    expected_status = (
        "complete" if successful == total
        else "partial" if successful
        else "failed"
    )

    require(
        snapshot.get("status") == expected_status,
        "Snapshot status does not match results",
    )

    # Reject non-serializable values and NaN/Infinity.
    encode_json(snapshot)

    return started, completed


def open_candidate(
    db_path, read_only=False, *, allow_production=False
):
    """Open V2 storage with explicit production authorization."""

    requested = Path(db_path).absolute()
    # Protect the designated production path even when absent.
    if (
        not allow_production
        and requested.resolve(strict=False)
        == Path(DEFAULT_DB).resolve(strict=False)
    ):
        raise RuntimeError(
            "Production database requires explicit authorization"
        )

    path = requested.resolve(strict=True)
    configured = Path(DEFAULT_DB).absolute()
    production = configured.resolve()

    is_production = path == production or (
        production.exists()
        and path.samefile(production)
    )

    if is_production:
        if allow_production is not True:
            raise RuntimeError(
                "Production snapshot storage is not enabled"
            )

        if (
            requested != configured
            or production != configured
            or requested.is_symlink()
            or path.stat().st_nlink != 1
        ):
            raise RuntimeError(
                "Production database alias rejected"
            )

    elif allow_production:
        raise RuntimeError(
            "Production authorization requires the production path"
        )

    connection = open_database(
        path,
        read_only=read_only,
    )

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        if schema_version(connection) != DATABASE_VERSION:
            raise RuntimeError(
                "Snapshot storage requires database V2"
            )

    except BaseException:
        connection.close()
        raise

    return connection


def store_snapshot(snapshot, db_path, *, allow_production=False):
    """Insert an entire snapshot in one transaction."""

    started, completed = validate_snapshot(snapshot)
    summary = snapshot["collection_summary"]

    with closing(
        open_candidate(
            db_path, allow_production=allow_production
        )
    ) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            enforce_write_capacity(connection, db_path)

            connection.execute(
                """
                INSERT INTO collection_runs (
                    snapshot_id,
                    schema_version,
                    hostname,
                    started_at_utc,
                    completed_at_utc,
                    duration_seconds,
                    status,
                    total_collectors,
                    successful_collectors,
                    failed_collectors
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot["snapshot_id"],
                    snapshot["schema_version"],
                    snapshot["hostname"],
                    started,
                    completed,
                    snapshot["duration_seconds"],
                    snapshot["status"],
                    summary["total"],
                    summary["successful"],
                    summary["failed"],
                ),
            )

            for name, result in snapshot["collectors"].items():
                data = result["data"]
                error = result["error"]

                connection.execute(
                    """
                    INSERT INTO collector_results (
                        snapshot_id,
                        collector_name,
                        status,
                        duration_seconds,
                        data_json,
                        error_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        snapshot["snapshot_id"],
                        name,
                        result["status"],
                        result["duration_seconds"],
                        encode_json(data)
                        if data is not None else None,
                        encode_json(error)
                        if error is not None else None,
                    ),
                )

    return snapshot["snapshot_id"]


def read_snapshot(snapshot_id, db_path, *, allow_production=False):
    """Reconstruct a stored snapshot."""

    with closing(
        open_candidate(db_path, read_only=True, allow_production=allow_production)
    ) as connection:

        connection.row_factory = sqlite3.Row

        run = connection.execute(
            """
            SELECT * FROM collection_runs
            WHERE snapshot_id = ?
            """,
            (snapshot_id,),
        ).fetchone()

        if run is None:
            raise KeyError(snapshot_id)

        rows = connection.execute(
            """
            SELECT * FROM collector_results
            WHERE snapshot_id = ?
            ORDER BY collector_name
            """,
            (snapshot_id,),
        ).fetchall()

        result = {
            "schema_version": run["schema_version"],
            "snapshot_id": run["snapshot_id"],
            "hostname": run["hostname"],
            "started_at_utc": run["started_at_utc"],
            "completed_at_utc": run["completed_at_utc"],
            "duration_seconds": run["duration_seconds"],
            "status": run["status"],
            "collection_summary": {
                "total": run["total_collectors"],
                "successful": run["successful_collectors"],
                "failed": run["failed_collectors"],
            },
            "collectors": {
                row["collector_name"]: {
                    "status": row["status"],
                    "duration_seconds": row["duration_seconds"],
                    "data": json.loads(row["data_json"])
                    if row["data_json"] is not None else None,
                    "error": json.loads(row["error_json"])
                    if row["error_json"] is not None else None,
                }
                for row in rows
            },
        }

        validate_snapshot(result)

        return result


def candidate_summary(db_path):
    """Inspect a V2 candidate without modifying it."""

    with closing(
        open_candidate(db_path, read_only=True)
    ) as connection:

        verify_integrity(connection)

        counts = {
            table: connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
            for table in (
                "system_metrics",
                "collection_runs",
                "collector_results",
            )
        }

        statuses = dict(connection.execute(
            """
            SELECT status, COUNT(*)
            FROM collection_runs
            GROUP BY status
            """
        ))

        latest = connection.execute(
            """
            SELECT snapshot_id
            FROM collection_runs
            ORDER BY started_at_utc DESC, snapshot_id DESC
            LIMIT 1
            """
        ).fetchone()

    return {
        "database": str(Path(db_path).resolve()),
        "schema_version": DATABASE_VERSION,
        "legacy_observations": counts["system_metrics"],
        "collection_runs": counts["collection_runs"],
        "collector_results": counts["collector_results"],
        "snapshot_statuses": statuses,
        "latest_snapshot_id": latest[0] if latest else None,
        "integrity": "ok",
        "foreign_key_check": "ok",
        "file_size_bytes": Path(db_path).stat().st_size,
    }


def main():
    parser = argparse.ArgumentParser(
        description="V2 candidate snapshot storage"
    )

    parser.add_argument(
        "--db", type=Path, required=True
    )

    parser.add_argument(
        "action",
        choices=("record", "summary", "show"),
    )

    parser.add_argument("--snapshot-id")

    args = parser.parse_args()

    if args.action == "record":
        # Verify candidate before performing collection.
        with closing(
            open_candidate(args.db, read_only=True)
        ):
            pass

        from collectors.snapshot import collect_snapshot

        snapshot = collect_snapshot()

        identifier = store_snapshot(snapshot, args.db)

        result = {
            "snapshot_id": identifier,
            "status": snapshot["status"],
            "collection_summary": snapshot["collection_summary"],
            "stored": True,
        }

    elif args.action == "summary":
        result = candidate_summary(args.db)

    else:
        if not args.snapshot_id:
            parser.error("--snapshot-id is required for show")

        result = read_snapshot(
            args.snapshot_id, args.db
        )

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
