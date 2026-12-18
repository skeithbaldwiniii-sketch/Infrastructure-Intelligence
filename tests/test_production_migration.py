"""Regression tests for controlled production migration."""

import shutil
import sqlite3

from contextlib import closing

import pytest

from database import production_migration as production
from database import migration
from database.inspection import inspect_database
from database.storage import (
    initialize_database,
    insert_system_metrics,
)
from scripts.rehearse_backup import checksum


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    source = tmp_path / "production.sqlite3"
    backup = tmp_path / "backup.sqlite3"

    initialize_database(source)

    insert_system_metrics({
        "schema_version": 1,
        "timestamp_utc": "2026-12-15T12:00:00+00:00",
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
    }, source)

    shutil.copyfile(source, backup)

    monkeypatch.setattr(
        production, "DEFAULT_DB", source
    )

    return source, backup


def test_dry_run_preserves_database(deployment):
    source, backup = deployment

    before = source.read_bytes()

    report = production.migrate_production(
        backup, checksum(backup)
    )

    assert report["mode"] == "DRY_RUN"
    assert report["schema_version"] == 1
    assert report["migration_applied"] is False
    assert report["legacy_observations"] == 1
    assert source.read_bytes() == before


def test_authorized_migration(deployment):
    source, backup = deployment

    backup_before = backup.read_bytes()

    report = production.migrate_production(
        backup, checksum(backup), apply=True
    )

    assert report["schema_version"] == 2
    assert report["migration_applied"] is True

    inspection = inspect_database(source)

    assert inspection["legacy_observations"] == 1
    assert inspection["collection_runs"] == 0
    assert inspection["collector_results"] == 0

    with closing(sqlite3.connect(source)) as live:
        with closing(sqlite3.connect(backup)) as saved:
            assert (
                migration.legacy_observations(live)
                == migration.legacy_observations(saved)
            )

    assert backup.read_bytes() == backup_before


def test_invalid_backup_checksum(deployment):
    source, backup = deployment

    before = source.read_bytes()

    with pytest.raises(
        RuntimeError, match="Backup checksum mismatch"
    ):
        production.migrate_production(
            backup, "0" * 64, apply=True
        )

    assert source.read_bytes() == before


def test_backup_content_mismatch(deployment):
    source, backup = deployment

    before = source.read_bytes()

    with closing(sqlite3.connect(backup)) as connection:
        with connection:
            connection.execute(
                "CREATE TABLE unexpected (value INTEGER)"
            )

    with pytest.raises(
        RuntimeError, match="contents differ"
    ):
        production.migrate_production(
            backup, checksum(backup), apply=True
        )

    assert source.read_bytes() == before


def test_backup_alias_rejected(deployment):
    source, backup = deployment

    with pytest.raises(
        RuntimeError,
        match="Backup refers to production",
    ):
        production.migrate_production(
            source, checksum(source), apply=True
        )


def test_repeated_migration_rejected(deployment):
    source, backup = deployment

    production.migrate_production(
        backup, checksum(backup), apply=True
    )

    before = source.read_bytes()

    with pytest.raises(RuntimeError):
        production.migrate_production(
            backup, checksum(backup), apply=True
        )

    assert source.read_bytes() == before


def test_migration_failure_rolls_back(
    deployment, monkeypatch
):
    source, backup = deployment

    before = source.read_bytes()

    monkeypatch.setattr(
        migration,
        "MIGRATION_STATEMENTS",
        (*migration.MIGRATION_STATEMENTS, "INVALID SQL"),
    )

    with pytest.raises(sqlite3.OperationalError):
        production.migrate_production(
            backup, checksum(backup), apply=True
        )

    assert source.read_bytes() == before

    report = inspect_database(source)

    assert report["schema_version"] == 1
    assert report["legacy_observations"] == 1
