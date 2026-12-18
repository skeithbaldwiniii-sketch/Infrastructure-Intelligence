"""Regression tests for unified telemetry collection."""

from datetime import datetime
from uuid import UUID

from collectors import snapshot


def mock_collectors(monkeypatch):
    monkeypatch.setattr(
        snapshot.system_metrics,
        "collect_system_metrics",
        lambda: {"cpu_percent": 15.0},
    )

    monkeypatch.setattr(
        snapshot.host_health,
        "collect_host_health",
        lambda: {"temperature_c": 41.0},
    )

    monkeypatch.setattr(
        snapshot.network_metrics,
        "collect_network_metrics",
        lambda: {"gateway": {"status": "ok"}},
    )


def unavailable():
    raise RuntimeError("Simulated collector failure")


def test_complete_snapshot(monkeypatch):
    mock_collectors(monkeypatch)

    result = snapshot.collect_snapshot()

    assert result["status"] == "complete"

    assert result["collection_summary"] == {
        "total": 3,
        "successful": 3,
        "failed": 0,
    }

    assert set(result["collectors"]) == {
        "system",
        "host_health",
        "network",
    }


def test_partial_failure_isolated(monkeypatch):
    mock_collectors(monkeypatch)

    monkeypatch.setattr(
        snapshot.network_metrics,
        "collect_network_metrics",
        unavailable,
    )

    result = snapshot.collect_snapshot()

    assert result["status"] == "partial"
    assert result["collection_summary"]["successful"] == 2
    assert result["collection_summary"]["failed"] == 1

    network = result["collectors"]["network"]

    assert network["status"] == "failed"
    assert network["data"] is None
    assert network["error"]["type"] == "RuntimeError"

    assert result["collectors"]["system"]["data"] == {
        "cpu_percent": 15.0,
    }


def test_all_collectors_failed(monkeypatch):
    monkeypatch.setattr(
        snapshot.system_metrics,
        "collect_system_metrics",
        unavailable,
    )

    monkeypatch.setattr(
        snapshot.host_health,
        "collect_host_health",
        unavailable,
    )

    monkeypatch.setattr(
        snapshot.network_metrics,
        "collect_network_metrics",
        unavailable,
    )

    result = snapshot.collect_snapshot()

    assert result["status"] == "failed"
    assert result["collection_summary"]["failed"] == 3


def test_snapshot_identity_and_timestamps(monkeypatch):
    mock_collectors(monkeypatch)

    first = snapshot.collect_snapshot()
    second = snapshot.collect_snapshot()

    assert UUID(first["snapshot_id"]).version == 4
    assert first["snapshot_id"] != second["snapshot_id"]

    started = datetime.fromisoformat(
        first["started_at_utc"]
    )

    completed = datetime.fromisoformat(
        first["completed_at_utc"]
    )

    assert started.utcoffset().total_seconds() == 0
    assert completed >= started
    assert first["duration_seconds"] >= 0


def test_failed_probe_preserves_measurement(monkeypatch):
    mock_collectors(monkeypatch)

    monkeypatch.setattr(
        snapshot.network_metrics,
        "collect_network_metrics",
        lambda: {
            "gateway": {"status": "failed"},
        },
    )

    result = snapshot.collect_snapshot()

    assert result["status"] == "complete"

    network = result["collectors"]["network"]

    assert network["status"] == "collected"
    assert network["data"]["gateway"]["status"] == "failed"


def test_invalid_collector_output():
    result = snapshot.execute_collector(
        lambda: None
    )

    assert result["status"] == "failed"
    assert result["error"]["type"] == "TypeError"
