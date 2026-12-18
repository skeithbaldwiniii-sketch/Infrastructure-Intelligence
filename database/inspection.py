"""Read-only inspection of supported telemetry databases."""

import argparse
import json

from contextlib import closing
from pathlib import Path

from database.storage import DEFAULT_DB, open_database
from database.migration import schema_version, verify_integrity


def inspect_database(db_path=DEFAULT_DB):
    """Inspect V1 or V2 without modifying either database."""

    path = Path(db_path).resolve()

    with closing(
        open_database(path, read_only=True)
    ) as connection:

        connection.execute("BEGIN")
        version = schema_version(connection)

        if version not in (1, 2):
            raise RuntimeError(
                f"Unsupported database schema: {version}"
            )

        verify_integrity(connection)

        legacy = connection.execute(
            "SELECT COUNT(*) FROM system_metrics"
        ).fetchone()[0]

        report = {
            "database": str(path),
            "schema_version": version,
            "legacy_observations": legacy,
            "collection_runs": 0,
            "collector_results": 0,
            "successful_system_results": 0,
            "snapshot_statuses": {},
            "integrity": "ok",
            "foreign_key_check": "ok",
            "snapshot_consistency": "not_applicable",
        }

        if version == 2:
            inconsistent = connection.execute(
                """
                SELECT r.snapshot_id
                FROM collection_runs AS r
                LEFT JOIN collector_results AS c
                    ON r.snapshot_id = c.snapshot_id
                GROUP BY r.snapshot_id
                HAVING
                    COUNT(c.collector_name)
                        != r.total_collectors
                    OR r.total_collectors != 3
                    OR SUM(
                        CASE WHEN c.status = 'collected'
                        THEN 1 ELSE 0 END
                    ) != r.successful_collectors
                    OR SUM(
                        CASE WHEN c.status = 'failed'
                        THEN 1 ELSE 0 END
                    ) != r.failed_collectors
                    OR SUM(
                        CASE WHEN c.collector_name IN (
                            'system', 'host_health', 'network'
                        )
                        THEN 1 ELSE 0 END
                    ) != 3
                LIMIT 1
                """
            ).fetchone()

            if inconsistent:
                raise RuntimeError(
                    "Inconsistent snapshot: "
                    f"{inconsistent[0]}"
                )

            report["collection_runs"] = connection.execute(
                "SELECT COUNT(*) FROM collection_runs"
            ).fetchone()[0]

            report["collector_results"] = connection.execute(
                "SELECT COUNT(*) FROM collector_results"
            ).fetchone()[0]

            report["successful_system_results"] = (
                connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM collector_results
                    WHERE collector_name = 'system'
                    AND status = 'collected'
                    """
                ).fetchone()[0]
            )

            report["snapshot_statuses"] = dict(
                connection.execute(
                    """
                    SELECT status, COUNT(*)
                    FROM collection_runs
                    GROUP BY status
                    """
                )
            )

            report["snapshot_consistency"] = "ok"

    report["file_size_bytes"] = path.stat().st_size

    return report


def main():
    parser = argparse.ArgumentParser(
        description="Inspect telemetry database health"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
    )

    args = parser.parse_args()

    print(json.dumps(
        inspect_database(args.db),
        indent=4,
        allow_nan=False,
    ))


if __name__ == "__main__":
    main()
