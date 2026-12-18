"""Rehearse database backup, restoration and rollback."""

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile

from contextlib import closing
from pathlib import Path

from database.storage import DEFAULT_DB, open_database
from database.inspection import inspect_database
from database.migration import migrate_candidate
from database.snapshot_storage import (
    read_snapshot,
    store_snapshot,
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def checksum(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(
            handle, "sha256"
        ).hexdigest()


def logical_checksum(path):
    """Hash database schema, version and logical contents."""

    digest = hashlib.sha256()

    with closing(
        open_database(path, read_only=True)
    ) as connection:

        connection.execute("BEGIN")

        version = connection.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        digest.update(f"version={version}\n".encode())

        for statement in connection.iterdump():
            digest.update(statement.encode("utf-8"))
            digest.update(b"\n")

    return digest.hexdigest()


def verify_copy(source, destination):
    report = inspect_database(destination)

    require(
        logical_checksum(source)
        == logical_checksum(destination),
        "Logical database contents differ",
    )

    return report


def backup_new(source, destination):
    """Create a verified backup without overwriting files."""

    source = Path(source).resolve(strict=True)
    destination = Path(destination)

    inspect_database(source)

    destination.touch(
        mode=0o600,
        exist_ok=False,
    )

    with closing(
        open_database(source, read_only=True)
    ) as original:

        with closing(
            sqlite3.connect(destination)
        ) as backup:

            original.backup(backup)

    return verify_copy(source, destination)


def rehearse(candidate):
    os.umask(0o077)

    original = DEFAULT_DB.resolve(strict=True)
    candidate = candidate.resolve(strict=True)

    require(
        not original.samefile(candidate),
        "Source databases must be independent",
    )

    original_before = checksum(original)
    candidate_before = checksum(candidate)

    v1_report = inspect_database(original)
    v2_report = inspect_database(candidate)

    require(
        v1_report["schema_version"] == 1,
        "Expected original database V1",
    )

    require(
        v2_report["schema_version"] == 2,
        "Expected candidate database V2",
    )

    backup_root = Path.home() / "infrastructure_backups"

    backup_root.mkdir(
        mode=0o700,
        exist_ok=True,
    )

    bundle = Path(tempfile.mkdtemp(
        prefix="telemetry_verified_",
        dir=backup_root,
    ))

    v1_backup = bundle / "telemetry_v1.sqlite3"
    v2_backup = bundle / "telemetry_v2_candidate.sqlite3"

    print("===== CREATE VERIFIED BACKUPS =====")

    backup_new(original, v1_backup)
    print("V1 backup: PASS")

    backup_new(candidate, v2_backup)
    print("V2 candidate backup: PASS")

    with tempfile.TemporaryDirectory(
        prefix="restore_rehearsal_",
        dir=bundle,
    ) as temporary:

        directory = Path(temporary)

        restored_v1 = directory / "restored_v1.sqlite3"
        restored_v2 = directory / "restored_v2.sqlite3"

        print("\n===== RESTORATION =====")

        backup_new(v1_backup, restored_v1)
        backup_new(v2_backup, restored_v2)

        print("V1 restoration: PASS")
        print("V2 restoration: PASS")

        with closing(
            open_database(restored_v2, read_only=True)
        ) as connection:

            identifiers = connection.execute(
                """
                SELECT snapshot_id
                FROM collection_runs
                ORDER BY started_at_utc
                """
            ).fetchall()

        require(
            len(identifiers) > 0,
            "No historical snapshots available",
        )

        for (identifier,) in identifiers:
            require(
                read_snapshot(identifier, restored_v2)
                == read_snapshot(identifier, candidate),
                "Restored snapshot differs from source",
            )

        print(
            f"Historical snapshots verified: "
            f"{len(identifiers)}"
        )

        print("\n===== SIMULATED MIGRATION =====")

        migrate_candidate(restored_v1)

        snapshot = read_snapshot(
            identifiers[0][0],
            restored_v2,
        )

        store_snapshot(snapshot, restored_v1)

        migrated = inspect_database(restored_v1)

        require(
            migrated["schema_version"] == 2
            and migrated["collection_runs"] == 1
            and migrated["collector_results"] == 3
            and migrated["legacy_observations"]
            == v1_report["legacy_observations"],
            "Simulated migration verification failed",
        )

        print("Migration of disposable V1 copy: PASS")
        print("Post-migration snapshot write: PASS")

        print("\n===== SIMULATED ROLLBACK =====")

        rollback = directory / "rollback.sqlite3"

        backup_new(v1_backup, rollback)

        # All connections are closed. Only disposable
        # rehearsal files may be replaced here.
        for path in (restored_v1, rollback):
            for suffix in ("-wal", "-shm", "-journal"):
                require(
                    not Path(str(path) + suffix).exists(),
                    "Unexpected SQLite sidecar file",
                )

        os.replace(rollback, restored_v1)

        rolled_back = verify_copy(
            v1_backup, restored_v1
        )

        require(
            rolled_back["schema_version"] == 1
            and rolled_back["collection_runs"] == 0,
            "Rollback verification failed",
        )

        print("V1 schema restored: PASS")
        print("Original observations restored: PASS")
        print("Logical content comparison: PASS")

    require(
        checksum(original) == original_before,
        "Original database changed",
    )

    require(
        checksum(candidate) == candidate_before,
        "Candidate database changed",
    )

    manifest = bundle / "SHA256SUMS"

    with manifest.open("x") as handle:
        for path in (v1_backup, v2_backup):
            handle.write(
                f"{checksum(path)}  {path.name}\n"
            )

    report = {
        "mode": "REHEARSAL_ONLY",
        "backup_directory": str(bundle),
        "original_database_unchanged": True,
        "candidate_database_unchanged": True,
        "v1_backup_verified": True,
        "v2_backup_verified": True,
        "v1_restoration": "PASS",
        "v2_restoration": "PASS",
        "historical_snapshots_verified": len(identifiers),
        "simulated_migration": "PASS",
        "post_migration_write": "PASS",
        "simulated_rollback": "PASS",
        "temporary_files_removed": not directory.exists(),
        "production_migration": False,
    }

    with (bundle / "verification.json").open("x") as handle:
        json.dump(report, handle, indent=4)

    return report


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--candidate",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    report = rehearse(args.candidate)

    print("\n===== FINAL REPORT =====")
    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
