"""Regression tests for bounded shadow alert ingestion."""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import pytest

from analytics import alert_ingestion, alert_store
from analytics.connectivity import PROBES


START = datetime(2026, 12, 16, tzinfo=UTC)
NOW = START + timedelta(hours=4, minutes=6)


def record(minute):
    return {
        "snapshot_id": f"snapshot-{minute}",
        "hostname": "test-host",
        "started_at_utc": (
            START + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "data": {
            name: {"status": "ok", field: 5}
            for name, (field, _) in PROBES.items()
        },
    }


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setattr(
        alert_store.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=8 * 1024**3),
    )

    records = [
        record(minute)
        for minute in range(0, 241, 60)
    ]

    def history(
        collector,
        *,
        hostname,
        start=None,
        end=None,
        limit=10000,
    ):
        assert collector == "network"
        assert hostname == "test-host"

        selected = [
            item for item in records
            if (
                start is None
                or datetime.fromisoformat(item["started_at_utc"])
                >= datetime.fromisoformat(start)
            )
            and (
                end is None
                or datetime.fromisoformat(item["started_at_utc"])
                < datetime.fromisoformat(end)
            )
        ]

        selected.sort(
            key=lambda item: item["started_at_utc"]
        )

        return {
            "records": selected[-limit:],
            "truncated": len(selected) > limit,
        }

    monkeypatch.setattr(
        alert_ingestion,
        "query_history",
        history,
    )

    path = tmp_path / "alerts.sqlite3"

    alert_store.initialize_store(
        path,
        hostname="test-host",
    )

    return path, records


def ingest(path, **options):
    return alert_ingestion.run_ingestion(
        path,
        now=NOW,
        **options,
    )


def test_ingestion_bounded_catchup(environment):
    path, _ = environment

    first = ingest(
        path,
        start=START.isoformat(),
        max_hours=2,
    )

    assert first["published_hours"] == 2
    assert first["remaining_eligible_hours"] == 2

    second = ingest(path, max_hours=2)

    assert second["reconciled_hours"] == 2
    assert second["published_hours"] == 2
    assert second["remaining_eligible_hours"] == 0
    assert second["verified_source_hours"] == 4
    assert second["processed_snapshots"] == 4


def test_ingestion_no_duplicate_publication(environment):
    path, _ = environment

    ingest(path, start=START.isoformat())

    before = alert_store.inspect_store(path)

    result = ingest(path)

    assert result["published_hours"] == 0
    assert result["reconciled_hours"] == 4
    assert alert_store.inspect_store(path) == before


def test_ingestion_settling_buffer(environment):
    path, _ = environment

    result = alert_ingestion.run_ingestion(
        path,
        start=START.isoformat(),
        now=START + timedelta(hours=2, minutes=4),
    )

    assert result["published_hours"] == 1


def test_ingestion_detects_older_source_change(environment):
    path, records = environment

    ingest(
        path,
        start=START.isoformat(),
        max_hours=3,
    )

    before = alert_store.inspect_store(path)

    records.append(record(1))

    with pytest.raises(RuntimeError, match="source hour changed"):
        ingest(path)

    assert alert_store.inspect_store(path) == before


def test_ingestion_preserves_empty_intermediate_hour(environment):
    path, records = environment

    records.pop(1)

    result = ingest(
        path,
        start=START.isoformat(),
    )

    assert result["published_hours"] == 4
    assert result["processed_snapshots"] == 3
    assert result["publications"][1]["snapshots"] == 0


def test_ingestion_rejects_empty_initial_hour(environment):
    path, records = environment

    records.pop(0)

    with pytest.raises(RuntimeError, match="Initial source hour"):
        ingest(path, start=START.isoformat())


def test_ingestion_requires_initial_start(environment):
    path, _ = environment

    with pytest.raises(ValueError, match="Initial source hour"):
        ingest(path)


def test_ingestion_rejects_unguarded_history(environment):
    path, records = environment

    alert_store.apply_batch(path, records[:1])

    with pytest.raises(RuntimeError, match="unguarded"):
        ingest(path)


def test_ingestion_fresh_source(environment):
    path, _ = environment

    result = alert_ingestion.run_ingestion(
        path,
        start=START.isoformat(),
        now=START + timedelta(hours=4, minutes=1),
    )

    freshness = result["source_freshness"]

    assert freshness["status"] == "fresh"
    assert freshness["age_seconds"] == 60


def test_ingestion_stale_source(environment):
    path, _ = environment

    result = ingest(
        path,
        start=START.isoformat(),
    )

    freshness = result["source_freshness"]

    assert freshness["status"] == "stale"
    assert freshness["age_seconds"] == 360
    assert result["published_hours"] == 4
    assert result["notifications_sent"] == 0


def test_ingestion_unavailable_source(environment):
    path, records = environment

    records.clear()

    result = ingest(
        path,
        start=START.isoformat(),
    )

    assert result["source_freshness"]["status"] == "unavailable"
    assert result["source_freshness"]["age_seconds"] is None
    assert result["published_hours"] == 0


def test_ingestion_rejects_concurrent_execution(environment):
    from scripts.maintenance_lock import maintenance_lock

    path, _ = environment

    before = alert_store.inspect_store(path)

    with maintenance_lock(path.parent):
        with pytest.raises((RuntimeError, BlockingIOError)):
            ingest(
                path,
                start=START.isoformat(),
            )

    assert alert_store.inspect_store(path) == before

    result = ingest(
        path,
        start=START.isoformat(),
    )

    assert result["published_hours"] == 4
