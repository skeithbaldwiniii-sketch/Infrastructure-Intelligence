"""Regression tests for version-aware database inspection."""

import sqlite3

from contextlib import closing
from pathlib import Path

import pytest

from database.inspection import inspect_database
from database.migration import rehearse_migration
from database.storage import initialize_database
from database.storage import database_summary


@pytest.fixture
def v1_database(tmp_path):
    path = tmp_path / "original.sqlite3"
    initialize_database(path)
    return path


@pytest.fixture
def v2_database(v1_database):
    report = rehearse_migration(v1_database)
    return Path(report["candidate"])


def seed_snapshot(path):
    """Insert one synthetic complete snapshot."""

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")

        with connection:
            connection.execute(
                """
                INSERT INTO collection_runs
                VALUES (
                    'synthetic-snapshot',
                    1,
                    'test-host',
                    '2026-12-15T12:00:00+00:00',
                    '2026-12-15T12:00:03+00:00',
                    3.0,
                    'complete',
                    3,
                    3,
                    0
                )
                """
            )

            for name in (
                "system",
                "host_health",
                "network",
            ):
                connection.execute(
                    """
                    INSERT INTO collector_results
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "synthetic-snapshot",
                        name,
                        "collected",
                        1.0,
                        "{}",
                        None,
                    ),
                )


def test_inspect_v1(v1_database):
    before = v1_database.read_bytes()

    report = inspect_database(v1_database)

    assert report["schema_version"] == 1
    assert report["legacy_observations"] == 0
    assert report["collection_runs"] == 0
    assert report["integrity"] == "ok"

    assert v1_database.read_bytes() == before


def test_inspect_v2(v2_database):
    before = v2_database.read_bytes()

    report = inspect_database(v2_database)

    assert report["schema_version"] == 2
    assert report["collection_runs"] == 0
    assert report["snapshot_consistency"] == "ok"

    assert v2_database.read_bytes() == before


def test_complete_snapshot_counts(v2_database):
    seed_snapshot(v2_database)

    report = inspect_database(v2_database)

    assert report["collection_runs"] == 1
    assert report["collector_results"] == 3
    assert report["successful_system_results"] == 1
    assert report["snapshot_statuses"] == {
        "complete": 1,
    }


def test_missing_collector_detected(v2_database):
    seed_snapshot(v2_database)

    with closing(sqlite3.connect(v2_database)) as connection:
        with connection:
            connection.execute(
                """
                DELETE FROM collector_results
                WHERE collector_name = 'network'
                """
            )

    with pytest.raises(
        RuntimeError,
        match="Inconsistent snapshot",
    ):
        inspect_database(v2_database)


def test_unknown_collector_detected(v2_database):
    seed_snapshot(v2_database)

    with closing(sqlite3.connect(v2_database)) as connection:
        with connection:
            connection.execute(
                """
                UPDATE collector_results
                SET collector_name = 'unexpected'
                WHERE collector_name = 'network'
                """
            )

    with pytest.raises(
        RuntimeError,
        match="Inconsistent snapshot",
    ):
        inspect_database(v2_database)


def test_unknown_version_rejected(v1_database):
    with closing(sqlite3.connect(v1_database)) as connection:
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(RuntimeError):
        inspect_database(v1_database)


def test_missing_database_not_created(tmp_path):
    path = tmp_path / "missing.sqlite3"

    with pytest.raises(sqlite3.OperationalError):
        inspect_database(path)

    assert not path.exists()


def test_legacy_interface_rejects_v2(v2_database):
    before = v2_database.read_bytes()

    with pytest.raises(RuntimeError):
        database_summary(v2_database)

    assert v2_database.read_bytes() == before
