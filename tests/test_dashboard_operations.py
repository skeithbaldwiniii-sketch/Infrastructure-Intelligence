"""Infrastructure operations dashboard regression tests."""

from datetime import datetime, UTC
from types import SimpleNamespace

import pytest

from scripts import dashboard_operations as operations


NOW = datetime(2026, 12, 17, 1, 30, tzinfo=UTC)


def test_operations_unit_parsing(monkeypatch):
    monkeypatch.setattr(
        operations.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=(
                "LoadState=loaded\n"
                "ActiveState=active\n"
                "UnitFileState=enabled\n"
            ),
        ),
    )

    result = operations.inspect_unit(
        "infrastructure-alerts.timer"
    )

    assert result["available"]
    assert result["properties"]["ActiveState"] == "active"


def test_operations_rejects_unknown_unit():
    with pytest.raises(ValueError, match="Unsupported"):
        operations.inspect_unit("unrelated.service")


def test_operations_systemctl_timeout(monkeypatch):
    def timeout(*args, **kwargs):
        raise operations.subprocess.TimeoutExpired(
            "systemctl", 2
        )

    monkeypatch.setattr(
        operations.subprocess, "run", timeout
    )

    result = operations.inspect_unit(
        "infrastructure-backup.service"
    )

    assert not result["available"]
    assert result["properties"] == {}


def make_bundle(root, name):
    bundle = root / name
    bundle.mkdir()

    for filename in ("alerts.sqlite3", "verification.json"):
        (bundle / filename).write_text("test content")

    return bundle


def test_operations_latest_backup(tmp_path):
    make_bundle(
        tmp_path,
        "alerts_20261216T010000Z_old",
    )

    make_bundle(
        tmp_path,
        "alerts_20261217T010000Z_new",
    )

    (tmp_path / ".pending_example").mkdir()

    result = operations.inspect_backup(
        tmp_path,
        "alerts",
        ("alerts.sqlite3", "verification.json"),
        now=NOW,
    )

    assert result["bundle_count"] == 2
    assert result["latest_bundle"].endswith("_new")
    assert result["age_hours"] == 0.5
    assert result["status"] == "files_present"
    assert not result["independently_reverified"]


def test_operations_incomplete_backup(tmp_path):
    bundle = make_bundle(
        tmp_path,
        "alerts_20261217T010000Z_test",
    )

    (bundle / "verification.json").unlink()

    result = operations.inspect_backup(
        tmp_path,
        "alerts",
        ("alerts.sqlite3", "verification.json"),
        now=NOW,
    )

    assert result["status"] == "incomplete"
    assert result["missing_files"] == ["verification.json"]


def test_operations_overdue_backup(tmp_path):
    make_bundle(
        tmp_path,
        "alerts_20261215T010000Z_old",
    )

    result = operations.inspect_backup(
        tmp_path,
        "alerts",
        ("alerts.sqlite3",),
        now=NOW,
    )

    assert result["status"] == "overdue"


def test_operations_unavailable_backup(tmp_path):
    result = operations.inspect_backup(
        tmp_path,
        "alerts",
        ("alerts.sqlite3",),
        now=NOW,
    )

    assert result["status"] == "unavailable"
    assert result["bundle_count"] == 0


def test_operations_rendering(tmp_path, monkeypatch):
    monkeypatch.setattr(
        operations, "BACKUP_ROOT", tmp_path
    )

    monkeypatch.setattr(
        operations,
        "inspect_unit",
        lambda unit: {
            "unit": unit,
            "available": True,
            "properties": {
                "ActiveState": "active",
            },
        },
    )

    monkeypatch.setattr(
        operations.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(
            total=32 * 1024**3,
            used=10 * 1024**3,
            free=22 * 1024**3,
        ),
    )

    report = operations.collect_operations(now=NOW)
    page = operations.render_operations(report)

    assert len(report["automation"]) == 4
    assert len(report["backups"]) == 3
    assert report["storage"]["above_reserve_bytes"] == 18 * 1024**3

    assert "Infrastructure operations" in page
    assert "Database backup inventory" in page
    assert "22.00 GiB" in page
    assert "does not independently establish backup integrity" in page
