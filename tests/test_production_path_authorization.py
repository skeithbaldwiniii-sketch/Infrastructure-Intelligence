"""Production authorization must precede file existence checks."""

import pytest

from database import snapshot_storage as storage


@pytest.mark.parametrize("parent_exists", [False, True])
def test_missing_production_path_requires_authorization(
    tmp_path, monkeypatch, parent_exists
):
    path = tmp_path / "production" / "telemetry.sqlite3"

    if parent_exists:
        path.parent.mkdir()

    monkeypatch.setattr(storage, "DEFAULT_DB", path)

    with pytest.raises(RuntimeError, match="authorization"):
        with storage.open_candidate(path):
            pytest.fail("Unauthorized database access")

    assert not path.exists()
    assert path.parent.exists() == parent_exists


def test_authorized_missing_database_is_not_created(
    tmp_path, monkeypatch
):
    path = tmp_path / "telemetry.sqlite3"

    monkeypatch.setattr(storage, "DEFAULT_DB", path)

    with pytest.raises(FileNotFoundError):
        with storage.open_candidate(
            path, allow_production=True
        ):
            pytest.fail("Missing database unexpectedly opened")

    assert not path.exists()
