"""Rehearse telemetry database migration on disposable copies."""

import argparse
import json
import sqlite3
import tempfile

from contextlib import closing
from pathlib import Path

from database.storage import (
    COLUMNS,
    DEFAULT_DB,
    open_database,
)


SOURCE_VERSION = 1
TARGET_VERSION = 2


MIGRATION_STATEMENTS = (
    """
    CREATE TABLE collection_runs (
        snapshot_id TEXT PRIMARY KEY NOT NULL,

        schema_version INTEGER NOT NULL
            CHECK (schema_version = 1),

        hostname TEXT NOT NULL
            CHECK (length(hostname) > 0),

        started_at_utc TEXT NOT NULL,
        completed_at_utc TEXT NOT NULL,

        duration_seconds REAL NOT NULL
            CHECK (duration_seconds >= 0),

        status TEXT NOT NULL
            CHECK (
                status IN ('complete', 'partial', 'failed')
            ),

        total_collectors INTEGER NOT NULL
            CHECK (total_collectors > 0),

        successful_collectors INTEGER NOT NULL
            CHECK (successful_collectors >= 0),

        failed_collectors INTEGER NOT NULL
            CHECK (failed_collectors >= 0),

        CHECK (
            successful_collectors + failed_collectors
            = total_collectors
        ),

        CHECK (
            (status = 'complete' AND failed_collectors = 0)
            OR
            (status = 'failed' AND successful_collectors = 0)
            OR
            (
                status = 'partial'
                AND successful_collectors > 0
                AND failed_collectors > 0
            )
        )
    ) STRICT, WITHOUT ROWID
    """,

    """
    CREATE TABLE collector_results (
        snapshot_id TEXT NOT NULL,

        collector_name TEXT NOT NULL
            CHECK (length(collector_name) > 0),

        status TEXT NOT NULL
            CHECK (status IN ('collected', 'failed')),

        duration_seconds REAL NOT NULL
            CHECK (duration_seconds >= 0),

        data_json TEXT,
        error_json TEXT,

        CHECK (
            data_json IS NULL
            OR (
                json_valid(data_json)
                AND json_type(data_json) = 'object'
            )
        ),

        CHECK (
            error_json IS NULL
            OR (
                json_valid(error_json)
                AND json_type(error_json) = 'object'
            )
        ),

        CHECK (
            (
                status = 'collected'
                AND data_json IS NOT NULL
                AND error_json IS NULL
            )
            OR
            (
                status = 'failed'
                AND data_json IS NULL
                AND error_json IS NOT NULL
            )
        ),

        PRIMARY KEY (snapshot_id, collector_name),

        FOREIGN KEY (snapshot_id)
            REFERENCES collection_runs(snapshot_id)
            ON DELETE CASCADE
    ) STRICT, WITHOUT ROWID
    """,

    """
    CREATE INDEX idx_collection_runs_host_time
    ON collection_runs(hostname, started_at_utc)
    """,

    """
    CREATE INDEX idx_collection_runs_time
    ON collection_runs(started_at_utc)
    """,

    """
    CREATE INDEX idx_collector_results_name
    ON collector_results(collector_name, status)
    """,
)


def schema_version(connection):
    return connection.execute(
        "PRAGMA user_version"
    ).fetchone()[0]


def verify_integrity(connection):
    integrity = connection.execute(
        "PRAGMA integrity_check"
    ).fetchall()

    if integrity != [("ok",)]:
        raise RuntimeError(
            f"Database integrity failure: {integrity}"
        )

    foreign_keys = connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if foreign_keys:
        raise RuntimeError(
            f"Foreign key violations: {foreign_keys}"
        )


def verify_v1_schema(connection):
    version = schema_version(connection)

    if version != SOURCE_VERSION:
        raise RuntimeError(
            f"Expected schema V1, found V{version}"
        )

    columns = tuple(
        row[1]
        for row in connection.execute(
            "PRAGMA table_info(system_metrics)"
        )
    )

    if columns != COLUMNS:
        raise RuntimeError(
            "Unexpected system_metrics schema"
        )


def legacy_observations(connection):
    """Read original observations in deterministic order."""

    return connection.execute(
        """
        SELECT *
        FROM system_metrics
        ORDER BY hostname, timestamp_utc
        """
    ).fetchall()


def migrate_candidate(candidate_path):
    """Apply migration to an isolated database candidate."""

    candidate_path = Path(candidate_path).resolve()

    if candidate_path == DEFAULT_DB.resolve():
        raise RuntimeError(
            "Production migration is not enabled"
        )

    if (
        DEFAULT_DB.exists()
        and candidate_path.exists()
        and candidate_path.samefile(DEFAULT_DB)
    ):
        raise RuntimeError(
            "Candidate refers to the production database"
        )

    with closing(
        open_database(candidate_path)
    ) as connection:

        connection.execute("PRAGMA foreign_keys = ON")

        with connection:
            connection.execute("BEGIN IMMEDIATE")

            verify_v1_schema(connection)
            verify_integrity(connection)

            before = legacy_observations(connection)

            for statement in MIGRATION_STATEMENTS:
                connection.execute(statement)

            connection.execute(
                f"PRAGMA user_version = {TARGET_VERSION}"
            )

            after = legacy_observations(connection)

            if before != after:
                raise RuntimeError(
                    "Legacy observations changed"
                )

            verify_integrity(connection)

        return {
            "candidate": str(candidate_path),
            "schema_version": schema_version(connection),
            "legacy_observations": len(after),
            "legacy_data_preserved": True,
            "collection_runs": connection.execute(
                "SELECT COUNT(*) FROM collection_runs"
            ).fetchone()[0],
            "collector_results": connection.execute(
                "SELECT COUNT(*) FROM collector_results"
            ).fetchone()[0],
            "integrity": "ok",
            "foreign_key_check": "ok",
        }


def rehearse_migration(source_path=DEFAULT_DB):
    """Copy a read-only source and migrate only the copy."""

    source_path = Path(source_path).resolve()

    with closing(
        open_database(source_path, read_only=True)
    ) as source:

        verify_v1_schema(source)
        verify_integrity(source)

        directory = Path(tempfile.mkdtemp(
            prefix="migration_rehearsal_",
            dir=source_path.parent,
        ))

        candidate = directory / "candidate.sqlite3"

        candidate.touch(
            mode=0o600,
            exist_ok=False,
        )

        with closing(
            sqlite3.connect(candidate)
        ) as destination:
            source.backup(destination)

    report = migrate_candidate(candidate)

    report["source"] = str(source_path)
    report["mode"] = "REHEARSAL_ONLY"

    return report


def main():
    parser = argparse.ArgumentParser(
        description="Rehearse telemetry schema migration"
    )

    parser.add_argument(
        "--source",
        type=Path,
        default=DEFAULT_DB,
    )

    args = parser.parse_args()

    report = rehearse_migration(args.source)

    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
