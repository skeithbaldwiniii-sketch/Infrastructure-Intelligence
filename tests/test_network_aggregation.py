"""Regression tests for historical network traffic aggregation."""

from datetime import datetime, timedelta, UTC

import pytest

from analytics import network_aggregation as net


START = datetime(2026, 12, 16, tzinfo=UTC)
END = START + timedelta(hours=2)


def row(seconds, received, sent, boot=1797290000):
    timestamp = (
        START + timedelta(seconds=seconds)
    ).isoformat()

    return {
        "hostname": "test-host",
        "started_at_utc": timestamp,
        "collector_status": "collected",
        "data": {
            "timestamp_utc": timestamp,
            "boot_time_epoch": boot,
            "interfaces": {
                "wlan0": {
                    "bytes_received": received,
                    "bytes_sent": sent,
                },
            },
        },
    }


def aggregate(records, previous=None):
    return net.aggregate_records(
        records,
        first=START,
        last=END,
        interface="wlan0",
        previous=previous,
    )


def test_network_aggregation_weighted_throughput():
    buckets = aggregate([
        row(0, 1000, 1000),
        row(30, 301000, 151000),
        row(90, 601000, 301000),
    ])

    first = buckets[0]

    assert first["snapshots"] == 3
    assert first["unpaired_snapshots"] == 1
    assert first["valid_intervals"] == 2
    assert first["received_bytes"] == 600000
    assert first["sent_bytes"] == 300000
    assert first["observed_seconds"] == 90

    assert first["weighted_download_bps"] == pytest.approx(
        600000 * 8 / 90
    )

    assert first["download_bps"]["mean"] == pytest.approx(
        60000
    )


def test_network_aggregation_preceding_snapshot():
    buckets = aggregate(
        [row(30, 7000, 4000)],
        previous=row(-30, 1000, 1000),
    )

    first = buckets[0]

    assert first["snapshots"] == 1
    assert first["unpaired_snapshots"] == 0
    assert first["valid_intervals"] == 1
    assert first["received_bytes"] == 6000
    assert first["sent_bytes"] == 3000
    assert first["observed_seconds"] == 60


def test_network_aggregation_hour_boundary():
    buckets = aggregate([
        row(3510, 1000, 1000),
        row(3570, 7000, 4000),
        row(3630, 13000, 7000),
    ])

    first, second = buckets

    assert first["received_bytes"] == 6000
    assert second["received_bytes"] == 6000

    report = net.rollup_network(buckets)

    assert report["received_bytes"] == 12000
    assert report["sent_bytes"] == 6000
    assert report["observed_seconds"] == 120
    assert report["valid_intervals"] == 2
    assert report["weighted_download_bps"] == 800


def test_network_aggregation_excludes_gaps():
    buckets = aggregate([
        row(0, 1000, 1000),
        row(300, 31000, 16000),
        row(360, 37000, 19000),
    ])

    first = buckets[0]

    assert first["valid_intervals"] == 1
    assert first["excluded_intervals"] == 1

    assert first["interval_statuses"][
        "collection_gap"
    ] == 1

    assert first["received_bytes"] == 6000
    assert first["observed_seconds"] == 60


def test_network_aggregation_empty_hours():
    report = net.rollup_network(aggregate([]))

    assert report["snapshots"] == 0
    assert report["hours_without_snapshots"] == 2
    assert report["weighted_download_bps"] is None
    assert report["download_bps"]["mean"] is None


def test_network_aggregation_rejects_truncation(monkeypatch):
    monkeypatch.setattr(
        net,
        "query_history",
        lambda *args, **kwargs: {"truncated": True},
    )

    with pytest.raises(RuntimeError, match="truncated"):
        net.summarize_hourly_network(
            hostname="test-host",
            start=START.isoformat(),
            end=END.isoformat(),
        )
