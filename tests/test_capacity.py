"""Regression tests for telemetry capacity safeguards."""

import sqlite3

from contextlib import closing
from types import SimpleNamespace

import pytest

from database import capacity


def test_capacity_sets_page_limit(tmp_path):
    path = tmp_path / "capacity.sqlite3"

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE sample (value BLOB)")

        result = capacity.enforce_write_capacity(
            connection,
            path,
            max_db_bytes=1024 * 1024,
            min_free_bytes=0,
        )

        assert (
            result["maximum_pages"] * result["page_size"]
            <= 1024 * 1024
        )

        assert connection.execute(
            "PRAGMA max_page_count"
        ).fetchone()[0] == result["maximum_pages"]


def test_page_limit_prevents_growth(tmp_path):
    path = tmp_path / "limited.sqlite3"

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE sample (value BLOB)")

        page_size = connection.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        page_count = connection.execute(
            "PRAGMA page_count"
        ).fetchone()[0]

        capacity.enforce_write_capacity(
            connection,
            path,
            max_db_bytes=page_size * page_count,
            min_free_bytes=0,
        )

        with pytest.raises(sqlite3.OperationalError):
            with connection:
                connection.execute(
                    "INSERT INTO sample VALUES (?)",
                    (b"x" * 100000,),
                )

        assert connection.execute(
            "SELECT COUNT(*) FROM sample"
        ).fetchone()[0] == 0


def test_existing_oversized_database_rejected(tmp_path):
    path = tmp_path / "oversized.sqlite3"

    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE sample (value INTEGER)")

        with pytest.raises(capacity.CapacityError):
            capacity.enforce_write_capacity(
                connection,
                path,
                max_db_bytes=1,
                min_free_bytes=0,
            )


def test_low_filesystem_space_rejected(
    tmp_path, monkeypatch
):
    path = tmp_path / "lowspace.sqlite3"

    monkeypatch.setattr(
        capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=0),
    )

    with closing(sqlite3.connect(path)) as connection:
        with pytest.raises(capacity.CapacityError):
            capacity.enforce_write_capacity(
                connection,
                path,
            )
