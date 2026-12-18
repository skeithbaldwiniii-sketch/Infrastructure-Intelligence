"""Regression tests for isolated database migration."""

import sqlite3

from contextlib import closing

import pytest

from database import migration
from database.storage import initialize_database


@pytest.fixture
def source_db(tmp_path):
    path = tmp_path / "source.sqlite3"

    initialize_database(path)

    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute(
                """
                INSERT INTO system_metrics
                VALUES (
                    1,
                    '2026-12-15T01:00:00.000000+00:00',
                    'test-host',
                    15.0,
                    4,
                    4000,
                    3600,
                    400,
                    10.0,
                    2000,
                    0,
                    0.0,
                    '/',
                    10000,
                    3500,
                    6000,
                    36.8,
                    3600
                )
                """
            )

    return path


def test_rehearsal_preserves_source(source_db):
    before = source_db.read_bytes()

    report = migration.rehearse_migration(source_db)

    assert report["schema_version"] == 2
    assert report["legacy_observations"] == 1
    assert report["legacy_data_preserved"] is True
    assert report["integrity"] == "ok"
    assert report["foreign_key_check"] == "ok"

    assert source_db.read_bytes() == before


def test_migrated_tables_exist(source_db):
    report = migration.rehearse_migration(source_db)

    with closing(
        sqlite3.connect(report["candidate"])
    ) as connection:

        tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            )
        }

        assert tables == {
            "system_metrics",
            "collection_runs",
            "collector_results",
        }


def test_legacy_rows_identical(source_db):
    report = migration.rehearse_migration(source_db)

    with closing(
        sqlite3.connect(source_db)
    ) as source:

        with closing(
            sqlite3.connect(report["candidate"])
        ) as candidate:

            assert (
                migration.legacy_observations(source)
                == migration.legacy_observations(candidate)
            )

            assert migration.schema_version(source) == 1
            assert migration.schema_version(candidate) == 2


def test_incompatible_version_rejected(source_db):
    with closing(
        sqlite3.connect(source_db)
    ) as connection:
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(RuntimeError):
        migration.rehearse_migration(source_db)


def test_missing_source_not_created(tmp_path):
    path = tmp_path / "missing.sqlite3"

    with pytest.raises(sqlite3.OperationalError):
        migration.rehearse_migration(path)

    assert not path.exists()


def test_migration_rollback(source_db, monkeypatch):
    before = source_db.read_bytes()

    monkeypatch.setattr(
        migration,
        "MIGRATION_STATEMENTS",
        migration.MIGRATION_STATEMENTS + (
            "INVALID SQL STATEMENT",
        ),
    )

    with pytest.raises(sqlite3.OperationalError):
        migration.migrate_candidate(source_db)

    with closing(
        sqlite3.connect(source_db)
    ) as connection:

        assert migration.schema_version(connection) == 1

        tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            )
        }

        assert tables == {"system_metrics"}

    assert source_db.read_bytes() == before


def test_repeated_migration_rejected(source_db):
    report = migration.rehearse_migration(source_db)

    with pytest.raises(RuntimeError):
        migration.migrate_candidate(report["candidate"])


def test_orphan_collector_result_rejected(source_db):
    report = migration.rehearse_migration(source_db)

    with closing(
        sqlite3.connect(report["candidate"])
    ) as connection:

        connection.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(sqlite3.IntegrityError):
            with connection:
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
                        "missing-parent",
                        "system",
                        "collected",
                        1.0,
                        "{}",
                        None,
                    ),
                )


def test_production_path_protected():
    with pytest.raises(RuntimeError):
        migration.migrate_candidate(migration.DEFAULT_DB)
