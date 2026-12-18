"""Regression tests for transactional alert persistence."""

import sqlite3

from contextlib import closing
from datetime import datetime, timedelta, UTC

import pytest

from analytics.alert_lifecycle import replay_alerts
from analytics.alert_store import (
    initialize_store,
    inspect_store,
    apply_batch,
)
from analytics.connectivity import PROBES


@pytest.fixture(autouse=True)
def simulated_disk_space(monkeypatch):
    """Keep storage tests independent of filesystem capacity."""
    from types import SimpleNamespace
    from analytics import alert_store

    monkeypatch.setattr(
        alert_store.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=8 * 1024**3),
    )


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "alerts.sqlite3"
    initialize_store(path, hostname="test-host")
    return path


def record(minute, status="ok"):
    data = {
        name: {"status": "ok", field: 5}
        for name, (field, _) in PROBES.items()
    }

    data["external_dns"]["status"] = status

    return {
        "hostname": "test-host",
        "started_at_utc": (
            datetime(2026, 12, 16, tzinfo=UTC)
            + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "data": data,
    }


def test_store_initial_checkpoint(store):
    result = inspect_store(store)

    assert result["processed_snapshots"] == 0
    assert result["stored_events"] == 0
    assert result["last_processed_utc"] is None
    assert result["notifications_sent"] == 0


def test_store_resume_across_connections(store):
    apply_batch(store, [
        record(0, "failed"),
        record(1, "failed"),
    ])

    result = apply_batch(store, [
        record(2, "failed"),
        record(3, "failed"),
    ])

    assert result["processed_snapshots"] == 4
    assert result["alerts_opened"] == 1
    assert result["stored_events"] == 1
    assert result["unresolved_alerts"] == 1

    result = apply_batch(store, [
        record(4),
        record(5),
    ])

    assert result["alerts_recovered"] == 1
    assert result["stored_events"] == 2
    assert result["unresolved_alerts"] == 0


def test_store_matches_full_replay(store):
    records = [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
        record(3),
        record(4),
        record(7, "failed"),
        record(8, "failed"),
        record(9, "failed"),
    ]

    expected = replay_alerts(records)

    for item in records:
        apply_batch(store, [item])

    actual = inspect_store(store)

    assert actual["probe_states"] == expected["probe_states"]

    for field in (
        "collection_gaps",
        "alerts_opened",
        "alerts_recovered",
        "unresolved_alerts",
        "last_processed_utc",
    ):
        assert actual[field] == expected[field]


def test_store_rejects_repeated_batch(store):
    batch = [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
    ]

    apply_batch(store, batch)
    before = inspect_store(store)

    with pytest.raises(ValueError, match="chronological"):
        apply_batch(store, batch)

    assert inspect_store(store) == before


def test_store_transaction_rollback(store):
    apply_batch(store, [
        record(0, "failed"),
        record(1, "failed"),
    ])

    before = inspect_store(store)

    # Force an error after the event insert but before
    # the checkpoint update can complete.
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("""
            CREATE TRIGGER force_checkpoint_failure
            BEFORE UPDATE ON checkpoint
            BEGIN
                SELECT RAISE(ABORT, 'forced failure');
            END
        """)

    with pytest.raises(
        sqlite3.IntegrityError, match="forced failure"
    ):
        apply_batch(store, [record(2, "failed")])

    assert inspect_store(store) == before

    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("DROP TRIGGER force_checkpoint_failure")

    result = apply_batch(store, [record(2, "failed")])

    assert result["alerts_opened"] == 1
    assert result["stored_events"] == 1


def test_store_rejects_other_hostname(store):
    item = record(0)
    item["hostname"] = "wrong-host"

    before = inspect_store(store)

    with pytest.raises(ValueError, match="hostname"):
        apply_batch(store, [item])

    assert inspect_store(store) == before


def test_store_rejects_corrupted_checkpoint(store):
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("""
            UPDATE checkpoint
            SET payload = '{}'
            WHERE id = 1
        """)

    with pytest.raises(RuntimeError, match="checksum"):
        inspect_store(store)


def test_store_refuses_overwrite(store):
    before = inspect_store(store)

    with pytest.raises(FileExistsError):
        initialize_store(store, hostname="other-host")

    assert inspect_store(store) == before


@pytest.mark.parametrize("changes", [
    {"consecutive_failures": -1},
    {"state": "open"},
    {"state": "invalid"},
    {"consecutive_failures": 2},
])
def test_store_rejects_invalid_checkpoint_state(store, changes):
    import json
    from analytics.alert_store import encode, checksum

    apply_batch(store, [record(0)])

    with closing(sqlite3.connect(store)) as conn, conn:
        payload = conn.execute(
            "SELECT payload FROM checkpoint WHERE id = 1"
        ).fetchone()[0]

        checkpoint = json.loads(payload)

        checkpoint["probe_states"]["external_dns"].update(
            changes
        )

        payload = encode(checkpoint)

        conn.execute("""
            UPDATE checkpoint
            SET payload = ?, sha256 = ?
            WHERE id = 1
        """, (payload, checksum(payload)))

    with pytest.raises(RuntimeError, match="checkpoint"):
        inspect_store(store)


def test_store_rejects_corrupted_event_payload(store):
    apply_batch(store, [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
    ])

    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("""
            UPDATE alert_events SET payload = '{}'
        """)

    with pytest.raises(
        RuntimeError, match="event checksum"
    ):
        inspect_store(store)


def test_store_rejects_event_checkpoint_disagreement(store):
    import json
    from analytics.alert_store import encode, checksum

    apply_batch(store, [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
    ])

    with closing(sqlite3.connect(store)) as conn, conn:
        old_id, payload = conn.execute("""
            SELECT event_id, payload FROM alert_events
        """).fetchone()

        event = json.loads(payload)
        event["probe"] = "external_ipv6"
        payload = encode(event)

        conn.execute("""
            UPDATE alert_events
            SET event_id = ?, payload = ?
            WHERE event_id = ?
        """, (checksum(payload), payload, old_id))

    with pytest.raises(
        RuntimeError, match="history and checkpoint mismatch"
    ):
        inspect_store(store)


def test_store_rejects_invalid_event_timestamps(store):
    import json
    from analytics.alert_store import encode, checksum

    apply_batch(store, [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
    ])

    with closing(sqlite3.connect(store)) as conn, conn:
        old_id, payload = conn.execute("""
            SELECT event_id, payload FROM alert_events
        """).fetchone()

        event = json.loads(payload)

        event["first_failure_utc"] = event["opened_at_utc"]
        payload = encode(event)

        conn.execute("""
            UPDATE alert_events
            SET event_id = ?, payload = ?
            WHERE event_id = ?
        """, (checksum(payload), payload, old_id))

    with pytest.raises(
        RuntimeError, match="event timestamps"
    ):
        inspect_store(store)


def test_store_low_space_blocks_initialization(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from analytics import alert_store

    monkeypatch.setattr(
        alert_store.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=1024),
    )

    path = tmp_path / "blocked.sqlite3"

    with pytest.raises(RuntimeError, match="free space"):
        initialize_store(path, hostname="test-host")

    assert not path.exists()


def test_store_low_space_blocks_update(store, monkeypatch):
    from types import SimpleNamespace
    from analytics import alert_store

    before = inspect_store(store)

    monkeypatch.setattr(
        alert_store.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=1024),
    )

    with pytest.raises(RuntimeError, match="free space"):
        apply_batch(store, [record(0)])

    # Read-only inspection remains available.
    assert inspect_store(store) == before


def test_store_rejects_existing_overcapacity(
    store, monkeypatch
):
    from analytics import alert_store

    before = inspect_store(store)

    monkeypatch.setattr(
        alert_store,
        "MAX_STORE_BYTES",
        1,
    )

    with pytest.raises(RuntimeError, match="capacity"):
        apply_batch(store, [record(0)])

    assert inspect_store(store) == before


def test_store_capacity_rolls_back_batch(
    store, monkeypatch
):
    from analytics import alert_store

    before = inspect_store(store)

    with closing(sqlite3.connect(store)) as conn:
        page_size = conn.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        page_count = conn.execute(
            "PRAGMA page_count"
        ).fetchone()[0]

    original_allocation = page_size * page_count

    monkeypatch.setattr(
        alert_store,
        "MAX_STORE_BYTES",
        original_allocation,
    )

    records = [
        record(
            minute,
            "failed" if minute % 5 < 3 else "ok",
        )
        for minute in range(500)
    ]

    with pytest.raises(sqlite3.OperationalError, match="full"):
        apply_batch(store, records)

    assert inspect_store(store) == before

    with closing(sqlite3.connect(store)) as conn:
        assert conn.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0] == "ok"

    assert store.stat().st_size <= original_allocation


def test_store_insufficient_initial_capacity(
    tmp_path, monkeypatch
):
    from analytics import alert_store

    monkeypatch.setattr(
        alert_store,
        "MAX_STORE_BYTES",
        1,
    )

    path = tmp_path / "undersized.sqlite3"

    with pytest.raises(RuntimeError, match="capacity"):
        initialize_store(path, hostname="test-host")

    assert not path.exists()


HOUR0 = "2026-12-16T00:00:00+00:00"
HOUR1 = "2026-12-16T01:00:00+00:00"
HOUR2 = "2026-12-16T02:00:00+00:00"


def hour_record(minute, status="ok"):
    item = record(minute, status)
    item["snapshot_id"] = f"snapshot-{minute}"
    return item


def test_store_verified_source_hours(store):
    first = [hour_record(0), hour_record(1)]
    second = [hour_record(60)]

    apply_batch(store, first, source_hour=HOUR0)

    result = apply_batch(
        store,
        second,
        source_hour=HOUR1,
        previous_records=first,
    )

    assert result["verified_source_hours"] == 2
    assert result["processed_snapshots"] == 3
    assert result["first_source_hour_utc"] == HOUR0
    assert result["source_end_utc"] == HOUR2


@pytest.mark.parametrize("change", [
    "late_arrival",
    "modified",
    "removed",
])
def test_store_rejects_changed_source(store, change):
    from copy import deepcopy

    first = [hour_record(0), hour_record(1)]

    apply_batch(store, first, source_hour=HOUR0)
    before = inspect_store(store)

    altered = deepcopy(first)

    if change == "late_arrival":
        altered.append(hour_record(2))

    elif change == "modified":
        altered[0]["data"]["external_dns"]["status"] = "failed"

    else:
        altered.pop()

    with pytest.raises(RuntimeError, match="source hour changed"):
        apply_batch(
            store,
            [hour_record(60)],
            source_hour=HOUR1,
            previous_records=altered,
        )

    assert inspect_store(store) == before


def test_store_empty_verified_hour(store):
    result = apply_batch(
        store,
        [],
        source_hour=HOUR0,
    )

    assert result["verified_source_hours"] == 1
    assert result["processed_snapshots"] == 0
    assert result["last_processed_utc"] is None

    result = apply_batch(
        store,
        [hour_record(60)],
        source_hour=HOUR1,
        previous_records=[],
    )

    assert result["verified_source_hours"] == 2
    assert result["processed_snapshots"] == 1


def test_store_guarded_history_rejects_unguarded_write(store):
    apply_batch(
        store,
        [hour_record(0)],
        source_hour=HOUR0,
    )

    before = inspect_store(store)

    with pytest.raises(RuntimeError, match="Guarded source"):
        apply_batch(store, [hour_record(60)])

    assert inspect_store(store) == before


def test_store_rejects_guarding_existing_unguarded_history(store):
    apply_batch(store, [hour_record(0)])

    with pytest.raises(RuntimeError, match="unguarded alert history"):
        apply_batch(
            store,
            [hour_record(60)],
            source_hour=HOUR1,
        )


def test_store_rejects_skipped_source_hour(store):
    first = [hour_record(0)]

    apply_batch(store, first, source_hour=HOUR0)

    with pytest.raises(RuntimeError, match="consecutive source hour"):
        apply_batch(
            store,
            [hour_record(120)],
            source_hour=HOUR2,
            previous_records=first,
        )


def test_store_audits_older_source_hour(store):
    from analytics.alert_store import audit_source_hour

    first = [hour_record(0)]
    second = [hour_record(60)]

    apply_batch(store, first, source_hour=HOUR0)

    apply_batch(
        store,
        second,
        source_hour=HOUR1,
        previous_records=first,
    )

    result = audit_source_hour(
        store,
        start=HOUR0,
        records=first,
    )

    assert result["verified"] is True
    assert result["snapshots"] == 1

    with pytest.raises(RuntimeError, match="source hour changed"):
        audit_source_hour(
            store,
            start=HOUR0,
            records=first + [hour_record(1)],
        )


def test_store_source_hour_transaction_rollback(store):
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("""
            CREATE TRIGGER force_source_failure
            BEFORE INSERT ON source_hours
            BEGIN
                SELECT RAISE(ABORT, 'forced source failure');
            END
        """)

    before = inspect_store(store)

    with pytest.raises(sqlite3.IntegrityError, match="forced source"):
        apply_batch(
            store,
            [hour_record(i, "failed") for i in range(3)],
            source_hour=HOUR0,
        )

    assert inspect_store(store) == before


def test_alert_backup_preserves_complete_state(store):
    from analytics.alert_backup import (
        verified_copy,
        inspect_copy,
    )

    apply_batch(
        store,
        [hour_record(i, "failed") for i in range(3)],
        source_hour=HOUR0,
    )

    destination = store.parent / "backup.sqlite3"

    result = verified_copy(store, destination)

    assert result["status"] == "verified"
    assert result["integrity"] == "ok"
    assert result["summary"]["stored_events"] == 1
    assert result["summary"]["unresolved_alerts"] == 1
    assert result["summary"]["verified_source_hours"] == 1

    assert inspect_copy(store) == inspect_copy(destination)
    assert destination.stat().st_mode & 0o777 == 0o600


def test_alert_restore_resumes_checkpoint(store):
    from analytics.alert_backup import verified_copy

    first = [
        hour_record(i, "failed")
        for i in range(57, 60)
    ]

    apply_batch(
        store,
        first,
        source_hour=HOUR0,
    )

    original = inspect_store(store)

    backup = store.parent / "backup.sqlite3"
    restored = store.parent / "restored.sqlite3"

    verified_copy(store, backup)
    verified_copy(backup, restored)

    assert inspect_store(restored) == original

    result = apply_batch(
        restored,
        [hour_record(60), hour_record(61)],
        source_hour=HOUR1,
        previous_records=first,
    )

    assert result["alerts_opened"] == 1
    assert result["alerts_recovered"] == 1
    assert result["unresolved_alerts"] == 0
    assert result["stored_events"] == 2
    assert result["verified_source_hours"] == 2

    assert inspect_store(store) == original
    assert inspect_store(backup) == original


def test_alert_backup_refuses_overwrite(store):
    from analytics.alert_backup import verified_copy

    destination = store.parent / "backup.sqlite3"

    verified_copy(store, destination)

    before = destination.read_bytes()

    with pytest.raises(FileExistsError):
        verified_copy(store, destination)

    assert destination.read_bytes() == before


def test_alert_backup_rejects_corrupted_source(store):
    from analytics.alert_backup import verified_copy

    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("""
            UPDATE checkpoint SET payload = '{}'
        """)

    destination = store.parent / "backup.sqlite3"

    with pytest.raises(RuntimeError, match="checksum"):
        verified_copy(store, destination)

    assert not destination.exists()
    assert not list(store.parent.glob(".alert_copy_*"))


def test_alert_backup_respects_ingestion_lock(store):
    from analytics.alert_backup import verified_copy
    from scripts.maintenance_lock import maintenance_lock

    destination = store.parent / "backup.sqlite3"

    with maintenance_lock(store.parent):
        with pytest.raises((RuntimeError, BlockingIOError)):
            verified_copy(store, destination)

    assert not destination.exists()


def test_production_alert_backup_bundle(store):
    from pathlib import Path
    from scripts.backup_alert_store import (
        create_backup,
        verify_bundle,
    )

    apply_batch(
        store,
        [hour_record(i, "failed") for i in range(3)],
        source_hour=HOUR0,
    )

    before = inspect_store(store)

    root = store.parent / "backups"

    result = create_backup(
        source=store,
        backup_root=root,
    )

    bundle = Path(result["backup_directory"])

    assert bundle.is_dir()
    assert result["status"] == "verified"
    assert result["summary"] == before
    assert result["backups_deleted"] == 0
    assert verify_bundle(bundle)["summary"] == before
    assert inspect_store(store) == before

    assert {item.name for item in bundle.iterdir()} == {
        "alerts.sqlite3",
        "verification.json",
        "SHA256SUMS",
    }

    assert not list(root.glob(".pending_*"))


def test_production_alert_backup_checksum_rejection(store):
    from pathlib import Path
    from scripts.backup_alert_store import (
        create_backup,
        verify_bundle,
    )

    result = create_backup(
        source=store,
        backup_root=store.parent / "backups",
    )

    bundle = Path(result["backup_directory"])

    (bundle / "SHA256SUMS").write_text("invalid\n")

    with pytest.raises(RuntimeError, match="checksum"):
        verify_bundle(bundle)


def test_production_alert_backup_failed_publication(store):
    from scripts.backup_alert_store import create_backup

    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute(
            "UPDATE checkpoint SET payload = '{}'"
        )

    root = store.parent / "backups"

    with pytest.raises(RuntimeError, match="checksum"):
        create_backup(
            source=store,
            backup_root=root,
        )

    assert not list(root.glob("alerts_*"))
    assert not list(root.glob(".pending_*"))


def test_production_alert_backups_are_unique(store):
    from scripts.backup_alert_store import create_backup

    root = store.parent / "backups"

    first = create_backup(
        source=store,
        backup_root=root,
    )

    second = create_backup(
        source=store,
        backup_root=root,
    )

    assert (
        first["backup_directory"]
        != second["backup_directory"]
    )

    assert len(list(root.glob("alerts_*"))) == 2
