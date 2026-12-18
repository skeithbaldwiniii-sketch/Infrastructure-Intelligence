"""Regression tests for historical network throughput."""

from copy import deepcopy

import pytest

from analytics.network import calculate_intervals


def network_row(timestamp, received, sent):
    return {
        "hostname": "test-host",
        "started_at_utc": timestamp,
        "collector_status": "collected",
        "data": {
            "timestamp_utc": timestamp,
            "boot_time_epoch": 1797290000,
            "interfaces": {
                "wlan0": {
                    "bytes_received": received,
                    "bytes_sent": sent,
                }
            },
        },
    }


@pytest.fixture
def observations():
    return [
        network_row(
            "2026-12-16T00:30:00+00:00",
            1000, 2000,
        ),
        network_row(
            "2026-12-16T00:31:00+00:00",
            61000, 32000,
        ),
    ]


def test_network_throughput(observations):
    result = calculate_intervals(observations, "wlan0")[0]

    assert result["status"] == "valid"
    assert result["elapsed_seconds"] == 60
    assert result["received_bytes"] == 60000
    assert result["sent_bytes"] == 30000
    assert result["download_bps"] == 8000
    assert result["upload_bps"] == 4000


@pytest.mark.parametrize(
    "condition, expected",
    [
        ("failed", "collector_failed"),
        ("missing", "interface_unavailable"),
        ("reboot", "reboot_detected"),
        ("reset", "counter_reset"),
        ("gap", "collection_gap"),
        ("duplicate", "invalid_interval"),
        ("hostname", "hostname_changed"),
    ],
)
def test_network_invalid_interval(
    observations, condition, expected
):
    current = observations[1]

    if condition == "failed":
        current["collector_status"] = "failed"
        current["data"] = None

    elif condition == "missing":
        current["data"]["interfaces"] = {}

    elif condition == "reboot":
        current["data"]["boot_time_epoch"] += 100

    elif condition == "reset":
        current["data"]["interfaces"]["wlan0"][
            "bytes_received"
        ] = 10

    elif condition == "gap":
        current["data"]["timestamp_utc"] = (
            "2026-12-16T00:35:00+00:00"
        )

    elif condition == "duplicate":
        current["data"]["timestamp_utc"] = (
            observations[0]["data"]["timestamp_utc"]
        )

    elif condition == "hostname":
        current["hostname"] = "other-host"

    result = calculate_intervals(observations, "wlan0")[0]

    assert result["status"] == expected
    assert result["download_bps"] is None
    assert result["upload_bps"] is None


def test_network_does_not_bridge_failed_samples(observations):
    failed = deepcopy(observations[0])

    failed["collector_status"] = "failed"
    failed["data"] = None

    rows = [observations[0], failed, observations[1]]

    result = calculate_intervals(rows, "wlan0")

    assert len(result) == 2
    assert all(
        row["status"] == "collector_failed"
        for row in result
    )


def test_network_zero_traffic(observations):
    observations[1]["data"]["interfaces"] = deepcopy(
        observations[0]["data"]["interfaces"]
    )

    result = calculate_intervals(observations, "wlan0")[0]

    assert result["status"] == "valid"
    assert result["download_bps"] == 0
    assert result["upload_bps"] == 0
