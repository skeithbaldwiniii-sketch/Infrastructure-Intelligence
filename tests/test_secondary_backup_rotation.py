"""Secondary backup rotation safeguards."""

import json

from datetime import datetime, timedelta, UTC

import pytest

from scripts import secondary_backup_rotation as rotation


START = datetime(2026, 12, 1, tzinfo=UTC)


def make_bundles(root, category, count):
    root.chmod(0o700)

    prefix = rotation.PREFIXES[category]
    names = []

    for index in range(count):
        created = START + timedelta(days=index)

        name = (
            f"{prefix}_"
            f"{created.strftime('%Y%m%dT%H%M%SZ')}_"
            f"{index:032x}"
        )

        bundle = root / name
        bundle.mkdir(mode=0o700)

        (bundle / "verification.json").write_text(
            json.dumps({
                "status": "verified",
                "created_at_utc": created.isoformat(),
            })
        )

        names.append(name)

    return names


def mock_verifier(bundle):
    return json.loads(
        (bundle / "verification.json").read_text()
    )


@pytest.fixture(autouse=True)
def verifiers(monkeypatch):
    monkeypatch.setattr(
        rotation,
        "verify_archive_backup",
        mock_verifier,
    )

    monkeypatch.setattr(
        rotation,
        "verify_alert_backup",
        mock_verifier,
    )


@pytest.mark.parametrize("category", ["archive", "alerts"])
def test_secondary_rotation(tmp_path, category):
    names = make_bundles(tmp_path, category, 9)

    plan = rotation.rotate_secondary(
        category,
        root=tmp_path,
    )

    assert plan["verified_backups"] == 9
    assert len(plan["retained"]) == 7
    assert set(plan["eligible_for_removal"]) == set(names[:2])
    assert plan["deleted"] == []

    assert all(
        (tmp_path / name).exists()
        for name in names
    )

    result = rotation.rotate_secondary(
        category,
        root=tmp_path,
        apply=True,
    )

    assert set(result["deleted"]) == set(names[:2])

    assert all(
        (tmp_path / name).exists()
        for name in names[2:]
    )

    assert all(
        not (tmp_path / name).exists()
        for name in names[:2]
    )


@pytest.mark.parametrize("category", ["archive", "alerts"])
def test_secondary_corruption_blocks_deletion(
    tmp_path, monkeypatch, category
):
    names = make_bundles(tmp_path, category, 9)

    def fail_on_oldest(bundle):
        if bundle.name == names[0]:
            raise RuntimeError("Corrupt backup")

        return mock_verifier(bundle)

    monkeypatch.setattr(
        rotation,
        "verify_archive_backup",
        fail_on_oldest,
    )

    monkeypatch.setattr(
        rotation,
        "verify_alert_backup",
        fail_on_oldest,
    )

    with pytest.raises(RuntimeError, match="Corrupt"):
        rotation.rotate_secondary(
            category,
            root=tmp_path,
            apply=True,
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


def test_secondary_preserves_legacy_alert(tmp_path):
    make_bundles(tmp_path, "alerts", 9)

    legacy = "alerts_20000101T000000Z_a1b2c3d4"
    bundle = tmp_path / legacy
    bundle.mkdir(mode=0o700)

    (bundle / "verification.json").write_text(
        '{"status": "verified"}'
    )

    result = rotation.rotate_secondary(
        "alerts",
        root=tmp_path,
        apply=True,
        protected_legacy=[legacy],
    )

    assert result["protected_legacy"] == [legacy]
    assert legacy not in result["deleted"]
    assert bundle.exists()
    assert len(result["retained"]) == 7


def test_secondary_missing_timestamp(tmp_path):
    names = make_bundles(tmp_path, "archive", 9)

    manifest = (
        tmp_path / names[0] / "verification.json"
    )

    manifest.write_text('{"status": "verified"}')

    with pytest.raises(KeyError):
        rotation.rotate_secondary(
            "archive",
            root=tmp_path,
            apply=True,
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


def test_secondary_minimum_retention(tmp_path):
    with pytest.raises(ValueError, match="three"):
        rotation.rotate_secondary(
            "archive",
            root=tmp_path,
            keep=2,
        )


def test_secondary_unknown_format(tmp_path):
    names = make_bundles(tmp_path, "alerts", 9)

    (tmp_path / "alerts_unknown_format").mkdir()

    with pytest.raises(RuntimeError, match="Unrecognized"):
        rotation.rotate_secondary(
            "alerts",
            root=tmp_path,
            apply=True,
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


def test_unconfigured_legacy_blocks_deletion(tmp_path):
    names = make_bundles(tmp_path, "alerts", 9)

    legacy = "alerts_20000101T000000Z_a1b2c3d4"
    (tmp_path / legacy).mkdir()

    with pytest.raises(RuntimeError, match="Unrecognized"):
        rotation.rotate_secondary(
            "alerts",
            root=tmp_path,
            apply=True,
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


def test_missing_protected_legacy_blocks_deletion(tmp_path):
    names = make_bundles(tmp_path, "alerts", 9)

    with pytest.raises(RuntimeError, match="missing"):
        rotation.rotate_secondary(
            "alerts",
            root=tmp_path,
            apply=True,
            protected_legacy=[
                "alerts_20000101T000000Z_a1b2c3d4"
            ],
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


def test_corrupt_protected_legacy_blocks_deletion(
    tmp_path, monkeypatch
):
    names = make_bundles(tmp_path, "alerts", 9)

    legacy = "alerts_20000101T000000Z_a1b2c3d4"
    (tmp_path / legacy).mkdir()

    def verifier(bundle):
        if bundle.name == legacy:
            raise RuntimeError("Corrupt legacy checkpoint")

        return mock_verifier(bundle)

    monkeypatch.setattr(
        rotation, "verify_alert_backup", verifier
    )

    with pytest.raises(RuntimeError, match="Corrupt"):
        rotation.rotate_secondary(
            "alerts",
            root=tmp_path,
            apply=True,
            protected_legacy=[legacy],
        )

    assert all(
        (tmp_path / name).exists()
        for name in names
    )


@pytest.mark.parametrize("name", [
    "../outside",
    "alerts_unknown_format",
    "alerts_20000101T000000Z_" + "a" * 32,
])
def test_invalid_legacy_protection_name(name):
    with pytest.raises(ValueError):
        rotation.validate_legacy_protection(
            "alerts", [name]
        )


def test_duplicate_legacy_protection():
    name = "alerts_20000101T000000Z_a1b2c3d4"

    with pytest.raises(ValueError, match="Duplicate"):
        rotation.validate_legacy_protection(
            "alerts", [name, name]
        )
