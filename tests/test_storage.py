"""Regression tests for telemetry database storage."""

import sqlite3

import pytest

from database.storage import (
    database_summary,
    initialize_database,
    insert_system_metrics,
)


@pytest.fixture
def metrics():
    return {
        "schema_version": 1,
        "timestamp_utc": "2026-12-15T01:00:00+00:00",
        "hostname": "test-host",
        "cpu_percent": 15.0,
        "cpu_logical_cores": 4,
        "memory_total_bytes": 4000,
        "memory_available_bytes": 3600,
        "memory_used_bytes": 400,
        "memory_percent": 10.0,
        "swap_total_bytes": 2000,
        "swap_used_bytes": 0,
        "swap_percent": 0.0,
        "disk_mountpoint": "/",
        "disk_total_bytes": 10000,
        "disk_used_bytes": 3500,
        "disk_free_bytes": 6000,
        "disk_percent": 36.8,
        "uptime_seconds": 3600,
    }


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.sqlite3"
    initialize_database(path)
    return path


def test_database_initialization(db_path):
    summary = database_summary(db_path)

    assert summary["schema_version"] == 1
    assert summary["observations"] == 0
    assert summary["integrity"] == ["ok"]


def test_insert_observation(db_path, metrics):
    insert_system_metrics(metrics, db_path)

    summary = database_summary(db_path)

    assert summary["observations"] == 1
    assert summary["unique_hosts"] == 1


def test_duplicate_rejected(db_path, metrics):
    insert_system_metrics(metrics, db_path)

    with pytest.raises(sqlite3.IntegrityError):
        insert_system_metrics(metrics, db_path)

    assert database_summary(db_path)["observations"] == 1


def test_multiple_observations(db_path, metrics):
    insert_system_metrics(metrics, db_path)

    metrics["timestamp_utc"] = "2026-12-15T01:01:00+00:00"

    insert_system_metrics(metrics, db_path)

    assert database_summary(db_path)["observations"] == 2


def test_multiple_hosts(db_path, metrics):
    insert_system_metrics(metrics, db_path)

    metrics["hostname"] = "second-host"

    insert_system_metrics(metrics, db_path)

    summary = database_summary(db_path)

    assert summary["observations"] == 2
    assert summary["unique_hosts"] == 2


def test_invalid_percentage(db_path, metrics):
    metrics["cpu_percent"] = 101

    with pytest.raises(ValueError):
        insert_system_metrics(metrics, db_path)

    assert database_summary(db_path)["observations"] == 0


def test_invalid_memory_consistency(db_path, metrics):
    metrics["memory_used_bytes"] = 999

    with pytest.raises(sqlite3.IntegrityError):
        insert_system_metrics(metrics, db_path)

    assert database_summary(db_path)["observations"] == 0


def test_missing_field(db_path, metrics):
    del metrics["hostname"]

    with pytest.raises(ValueError):
        insert_system_metrics(metrics, db_path)


def test_non_utc_timestamp(db_path, metrics):
    metrics["timestamp_utc"] = "2026-12-14T20:00:00-05:00"

    with pytest.raises(ValueError):
        insert_system_metrics(metrics, db_path)


def test_missing_database_not_created(tmp_path, metrics):
    missing = tmp_path / "missing.sqlite3"

    with pytest.raises(sqlite3.OperationalError):
        insert_system_metrics(metrics, missing)

    assert not missing.exists()


def test_incompatible_database_version(db_path, metrics):
    with sqlite3.connect(db_path) as connection:
        connection.execute("PRAGMA user_version = 99")

    with pytest.raises(RuntimeError):
        insert_system_metrics(metrics, db_path)


def test_reinitialization_preserves_data(db_path, metrics):
    insert_system_metrics(metrics, db_path)

    initialize_database(db_path)

    assert database_summary(db_path)["observations"] == 1


def test_unrelated_database_rejected(tmp_path):
    path = tmp_path / "unrelated.sqlite3"

    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE unrelated (id INTEGER)"
        )

    with pytest.raises(RuntimeError):
        initialize_database(path)


def test_reserved_disk_space_allowed(db_path, metrics):
    assert (
        metrics["disk_used_bytes"]
        + metrics["disk_free_bytes"]
        < metrics["disk_total_bytes"]
    )

    insert_system_metrics(metrics, db_path)

    assert database_summary(db_path)["observations"] == 1
