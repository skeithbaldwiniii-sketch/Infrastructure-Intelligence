"""Explicitly authorized production telemetry migration."""

import argparse
import json

from contextlib import closing
from pathlib import Path

from database import migration
from database.storage import DEFAULT_DB, open_database
from scripts.rehearse_backup import checksum


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def reject_sidecars(path):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)

        require(
            not sidecar.exists() and not sidecar.is_symlink(),
            f"Unexpected SQLite sidecar: {sidecar}",
        )


def migrate_production(
    backup_path,
    expected_backup_sha256,
    *,
    apply=False,
):
    """Validate or migrate the explicitly designated production DB."""

    configured_path = Path(DEFAULT_DB)

    require(
        not configured_path.is_symlink(),
        "Production database cannot be a symbolic link",
    )

    production = configured_path.resolve(strict=True)
    backup = Path(backup_path).resolve(strict=True)

    require(
        not production.samefile(backup),
        "Backup refers to production database",
    )

    require(
        production.stat().st_nlink == 1,
        "Production database has unexpected hard links",
    )

    reject_sidecars(production)
    reject_sidecars(backup)

    require(
        checksum(backup) == expected_backup_sha256.lower(),
        "Backup checksum mismatch",
    )

    with closing(
        open_database(backup, read_only=True)
    ) as reference:

        reference.execute("BEGIN")

        migration.verify_v1_schema(reference)
        migration.verify_integrity(reference)

        reference_dump = tuple(reference.iterdump())
        reference_rows = migration.legacy_observations(
            reference
        )

        with closing(
            open_database(production, read_only=not apply)
        ) as connection:

            connection.execute("PRAGMA foreign_keys = ON")

            with connection:

                connection.execute(
                    "BEGIN EXCLUSIVE" if apply else "BEGIN"
                )

                require(
                    connection.execute(
                        "PRAGMA journal_mode"
                    ).fetchone()[0] == "delete",
                    "Unexpected production journal mode",
                )

                migration.verify_v1_schema(connection)
                migration.verify_integrity(connection)

                before = migration.legacy_observations(
                    connection
                )

                require(
                    before == reference_rows,
                    "Production observations differ from backup",
                )

                require(
                    tuple(connection.iterdump()) == reference_dump,
                    "Production schema or contents differ from backup",
                )

                require(
                    checksum(backup)
                    == expected_backup_sha256.lower(),
                    "Backup changed during verification",
                )

                if apply:
                    for statement in migration.MIGRATION_STATEMENTS:
                        connection.execute(statement)

                    connection.execute(
                        f"PRAGMA user_version = "
                        f"{migration.TARGET_VERSION}"
                    )

                    after = migration.legacy_observations(
                        connection
                    )

                    require(
                        before == after,
                        "Legacy observations changed",
                    )

                    migration.verify_integrity(connection)

                    runs = connection.execute(
                        "SELECT COUNT(*) FROM collection_runs"
                    ).fetchone()[0]

                    results = connection.execute(
                        "SELECT COUNT(*) FROM collector_results"
                    ).fetchone()[0]

                    require(
                        runs == 0 and results == 0,
                        "Unexpected initial V2 contents",
                    )

                report = {
                    "mode": "APPLY" if apply else "DRY_RUN",
                    "database": str(production),
                    "backup": str(backup),
                    "backup_checksum_verified": True,
                    "backup_contents_match": True,
                    "schema_version": migration.schema_version(
                        connection
                    ),
                    "legacy_observations": len(before),
                    "legacy_data_preserved": True,
                    "collection_runs": 0,
                    "collector_results": 0,
                    "integrity": "ok",
                    "foreign_key_check": "ok",
                    "migration_applied": apply,
                }

    return report


def main():
    parser = argparse.ArgumentParser(
        description="Controlled production database migration"
    )

    parser.add_argument(
        "--backup",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--backup-sha256",
        required=True,
    )

    parser.add_argument(
        "--apply",
        action="store_true",
    )

    args = parser.parse_args()

    report = migrate_production(
        args.backup,
        args.backup_sha256,
        apply=args.apply,
    )

    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
