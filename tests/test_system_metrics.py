"""Tests for the system telemetry collector."""

import json
from datetime import datetime
from types import SimpleNamespace

from collectors import system_metrics


def test_collect_system_metrics(monkeypatch):
    """Verify the collector correctly maps system measurements."""

    monkeypatch.setattr(
        system_metrics.psutil,
        "cpu_percent",
        lambda interval: 16.0,
    )

    monkeypatch.setattr(
        system_metrics.psutil,
        "cpu_count",
        lambda logical: 4,
    )

    monkeypatch.setattr(
        system_metrics.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(
            total=4000,
            available=3600,
            percent=10.0,
        ),
    )

    monkeypatch.setattr(
        system_metrics.psutil,
        "swap_memory",
        lambda: SimpleNamespace(
            total=2000,
            used=0,
            percent=0.0,
        ),
    )

    monkeypatch.setattr(
        system_metrics.psutil,
        "disk_usage",
        lambda path: SimpleNamespace(
            total=10000,
            used=3500,
            free=6500,
            percent=35.0,
        ),
    )

    monkeypatch.setattr(
        system_metrics.socket,
        "gethostname",
        lambda: "test-host",
    )

    monkeypatch.setattr(
        system_metrics.psutil,
        "boot_time",
        lambda: 1000,
    )

    monkeypatch.setattr(
        system_metrics.time,
        "time",
        lambda: 4600,
    )

    metrics = system_metrics.collect_system_metrics()

    assert metrics["schema_version"] == 1
    assert metrics["hostname"] == "test-host"
    assert metrics["cpu_percent"] == 16.0
    assert metrics["cpu_logical_cores"] == 4
    assert metrics["memory_total_bytes"] == 4000
    assert metrics["memory_available_bytes"] == 3600
    assert metrics["memory_used_bytes"] == 400
    assert metrics["memory_percent"] == 10.0
    assert metrics["swap_total_bytes"] == 2000
    assert metrics["swap_used_bytes"] == 0
    assert metrics["swap_percent"] == 0.0
    assert metrics["disk_total_bytes"] == 10000
    assert metrics["disk_used_bytes"] == 3500
    assert metrics["disk_free_bytes"] == 6500
    assert metrics["disk_percent"] == 35.0
    assert metrics["disk_mountpoint"] == "/"
    assert metrics["uptime_seconds"] == 3600


def test_live_metrics_ranges():
    metrics = system_metrics.collect_system_metrics()

    for field in (
        "cpu_percent",
        "memory_percent",
        "swap_percent",
        "disk_percent",
    ):
        assert 0 <= metrics[field] <= 100

    assert metrics["uptime_seconds"] >= 0
    assert metrics["memory_total_bytes"] > 0
    assert metrics["disk_total_bytes"] > 0


def test_memory_consistency():
    metrics = system_metrics.collect_system_metrics()

    assert (
        metrics["memory_used_bytes"]
        + metrics["memory_available_bytes"]
        == metrics["memory_total_bytes"]
    )


def test_timestamp_is_timezone_aware():
    metrics = system_metrics.collect_system_metrics()
    timestamp = datetime.fromisoformat(metrics["timestamp_utc"])

    assert timestamp.utcoffset() is not None
    assert timestamp.utcoffset().total_seconds() == 0


def test_json_serialization():
    metrics = system_metrics.collect_system_metrics()
    serialized = json.dumps(metrics, allow_nan=False)

    assert json.loads(serialized) == metrics
