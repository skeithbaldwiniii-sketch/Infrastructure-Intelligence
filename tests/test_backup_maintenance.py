"""Regression tests for coordinated backup maintenance."""

import pytest

from scripts.maintenance_lock import maintenance_lock
from scripts import daily_backup


def test_maintenance_exclusive_lock(tmp_path):
    root = tmp_path / "rolling"

    with maintenance_lock(root):
        with pytest.raises(
            RuntimeError, match="Another maintenance"
        ):
            with maintenance_lock(root):
                pytest.fail("Second lock was acquired")


def test_maintenance_releases_lock_after_failure(tmp_path):
    root = tmp_path / "rolling"

    with pytest.raises(ValueError):
        with maintenance_lock(root):
            raise ValueError("Simulated failure")

    with maintenance_lock(root):
        assert root.exists()


def test_maintenance_rejects_symlink(tmp_path):
    root = tmp_path / "rolling"
    root.mkdir(mode=0o700)

    target = tmp_path / "protected.txt"
    target.write_text("Preserve this file")

    (root / ".maintenance.lock").symlink_to(target)

    with pytest.raises(OSError):
        with maintenance_lock(root):
            pytest.fail("Unsafe lock was acquired")

    assert target.read_text() == "Preserve this file"


@pytest.mark.parametrize("rotate", [False, True])
def test_maintenance_operation_order(
    tmp_path, monkeypatch, rotate
):
    operations = []

    def create(source, root):
        operations.append("backup")
        return {"status": "verified"}

    def rotation(root, *, apply):
        operations.append(("rotation", apply))
        return {"deleted": []}

    monkeypatch.setattr(
        daily_backup, "create_backup", create
    )

    monkeypatch.setattr(
        daily_backup, "rotate_backups", rotation
    )

    report = daily_backup.run_maintenance(
        source=tmp_path / "source.sqlite3",
        backup_root=tmp_path / "rolling",
        rotate=rotate,
    )

    assert operations == [
        "backup",
        ("rotation", rotate),
    ]

    assert report["status"] == "complete"


def test_maintenance_backup_failure_blocks_rotation(
    tmp_path, monkeypatch
):
    def fail_backup(source, root):
        raise RuntimeError("Simulated backup failure")

    def rotation(*args, **kwargs):
        pytest.fail("Rotation must not execute")

    monkeypatch.setattr(
        daily_backup, "create_backup", fail_backup
    )

    monkeypatch.setattr(
        daily_backup, "rotate_backups", rotation
    )

    with pytest.raises(
        RuntimeError, match="Simulated backup failure"
    ):
        daily_backup.run_maintenance(
            backup_root=tmp_path / "rolling",
            rotate=True,
        )
