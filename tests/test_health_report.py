"""Regression tests for unified infrastructure reporting."""

from datetime import datetime, timedelta, UTC

import pytest

from analytics.availability import EXPECTED_STATES
from analytics.connectivity import PROBES
from analytics.health_report import build_health_report
from analytics.host_diagnostics import (
    CURRENT_FLAGS,
    HISTORICAL_FLAGS,
)


START = datetime(2026, 12, 16, tzinfo=UTC)


def make_snapshot(minute):
    common = {
        "snapshot_id": f"snapshot-{minute}",
        "hostname": "test-host",
        "started_at_utc": (
            START + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "snapshot_status": "complete",
        "snapshot_duration": 3.0,
        "collector_duration": 1.0,
    }

    system = {
        **common,
        "data": {
            "cpu_percent": 15,
            "memory_percent": 10,
            "disk_percent": 35,
            "swap_percent": 0,
        },
    }

    hardware = {
        **common,
        "data": {
            "hardware": {
                "temperature_c": 40,
                "errors": {},
                "throttle_flags": {
                    flag: False
                    for flag in (
                        CURRENT_FLAGS + HISTORICAL_FLAGS
                    )
                },
            },
            "services": {
                name: {
                    "load_state": "loaded",
                    "active_state": expected,
                    "error": None,
                }
                for name, expected in EXPECTED_STATES.items()
            },
        },
    }

    network = {
        **common,
        "data": {
            name: {
                "status": "ok",
                field: 5,
            }
            for name, (field, _) in PROBES.items()
        },
    }

    return system, hardware, network


def report(*snapshots, end_minute=2):
    histories = [
        [snapshot[index] for snapshot in snapshots]
        for index in range(3)
    ]

    return build_health_report(
        *histories,
        hostname="test-host",
        start=START.isoformat(),
        end=(
            START + timedelta(minutes=end_minute)
        ).isoformat(),
    )


def test_health_report_normal():
    result = report(make_snapshot(0), make_snapshot(1))

    assert result["assessment"] == "no_flags_detected"
    assert result["window"]["observations"] == 2
    assert result["window"]["collector_records"] == 6
    assert result["window"]["coverage_warning"] is False

    assert result["hardware"]["affected_snapshots"] == 0
    assert result["incidents"]["incident_groups"] == 0
    assert result["notifications_sent"] == 0


def test_health_report_no_data():
    result = report()

    assert result["assessment"] == "no_data"
    assert result["window"]["observations"] == 0
    assert result["window"]["coverage_warning"] is True


def test_health_report_network_failure():
    snapshot = make_snapshot(0)

    snapshot[2]["data"]["external_dns"] = {
        "status": "failed",
    }

    result = report(snapshot, make_snapshot(1))

    assert result["assessment"] == "review"
    assert result["incidents"][
        "groups_by_priority"
    ]["review"] == 1


def test_health_report_host_failure():
    snapshot = make_snapshot(0)

    snapshot[1]["data"]["services"][
        "example-app.service"
    ]["active_state"] = "failed"

    result = report(snapshot, make_snapshot(1))

    assert result["assessment"] == "review"
    assert result["hardware"]["affected_snapshots"] == 1
    assert result["incidents"]["incident_groups"] == 0


def test_health_report_sustained_network_failure():
    snapshots = [make_snapshot(i) for i in range(3)]

    for snapshot in snapshots:
        snapshot[2]["data"]["external_dns"] = {
            "status": "failed",
        }

    result = report(*snapshots, end_minute=3)

    assert result["assessment"] == "attention"


def test_health_report_collection_gap():
    result = report(
        make_snapshot(0),
        make_snapshot(3),
        end_minute=4,
    )

    assert result["window"]["collection_gaps"] == 1
    assert result["window"]["coverage_warning"] is True
    assert result["assessment"] == "watch"


def test_health_report_boundary_gap():
    result = report(
        make_snapshot(3),
        make_snapshot(4),
        end_minute=5,
    )

    assert result["window"]["leading_gap_seconds"] == 180
    assert result["window"]["coverage_warning"] is True


def test_health_report_rejects_outside_window():
    with pytest.raises(ValueError, match="outside"):
        report(make_snapshot(3), end_minute=2)


def test_health_report_failed_system_collector():
    snapshot = make_snapshot(0)

    snapshot[0]["collector_status"] = "failed"
    snapshot[0]["data"] = None

    result = report(snapshot, make_snapshot(1))

    assert result["assessment"] == "review"
    assert result["resources"]["cpu_percent"]["missing"] == 1
