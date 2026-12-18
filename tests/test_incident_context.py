"""Regression tests for cross-system incident context."""

from copy import deepcopy
from datetime import datetime, timedelta, UTC

import pytest

from analytics.connectivity import PROBES
from analytics.incident_context import analyze_context


def make_snapshot(minute, cpu=15, slow=False):
    timestamp = (
        datetime(2026, 12, 16, tzinfo=UTC)
        + timedelta(minutes=minute)
    )

    common = {
        "snapshot_id": f"snapshot-{minute}",
        "hostname": "test-host",
        "started_at_utc": timestamp.isoformat(),
        "snapshot_status": "complete",
        "collector_status": "collected",
        "snapshot_duration": 3.0,
        "collector_duration": 1.0,
    }

    system = {
        **common,
        "data": {
            "cpu_percent": cpu,
            "memory_percent": 10,
            "disk_percent": 35,
            "swap_percent": 0,
        },
    }

    hardware = {
        **common,
        "data": {
            "hardware": {"temperature_c": 40},
            "services": {},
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

    if slow:
        network["data"]["external_dns"][
            "query_time_ms"
        ] = 120

    return system, hardware, network


def histories(*snapshots):
    return tuple(
        [snapshot[index] for snapshot in snapshots]
        for index in range(3)
    )


def test_context_affected_comparison():
    result = analyze_context(*histories(
        make_snapshot(0, cpu=10),
        make_snapshot(1, cpu=40, slow=True),
        make_snapshot(2, cpu=20),
    ))

    assert result["aligned_snapshots"] == 3
    assert result["affected"]["snapshots"] == 1
    assert result["unaffected"]["snapshots"] == 2

    assert result["affected"]["metrics"][
        "cpu_percent"
    ]["mean"] == 40

    assert result["unaffected"]["metrics"][
        "cpu_percent"
    ]["mean"] == 15

    assert result["causal_attribution"] is False


def test_context_joins_by_identity():
    system, hardware, network = histories(
        make_snapshot(0, cpu=10),
        make_snapshot(1, cpu=40, slow=True),
    )

    result = analyze_context(
        list(reversed(system)),
        list(reversed(hardware)),
        network,
    )

    context = result["groups"][0]["context"][0]

    assert context["snapshot_id"] == "snapshot-1"
    assert context["system"]["cpu_percent"] == 40

    assert context["host_health"]["hardware"][
        "temperature_c"
    ] == 40


def test_context_missing_identity():
    system, hardware, network = histories(
        make_snapshot(0),
        make_snapshot(1),
    )

    with pytest.raises(
        RuntimeError, match="alignment failed"
    ):
        analyze_context(
            system[:-1],
            hardware,
            network,
        )


def test_context_duplicate_identity():
    system, hardware, network = histories(
        make_snapshot(0)
    )

    with pytest.raises(
        RuntimeError, match="Duplicate snapshot"
    ):
        analyze_context(
            system + system,
            hardware,
            network,
        )


def test_context_metadata_mismatch():
    system, hardware, network = histories(
        make_snapshot(0)
    )

    system[0]["hostname"] = "wrong-host"

    with pytest.raises(
        RuntimeError, match="metadata mismatch"
    ):
        analyze_context(system, hardware, network)


def test_context_failed_system_collector():
    system, hardware, network = histories(
        make_snapshot(0, slow=True)
    )

    system[0]["collector_status"] = "failed"
    system[0]["data"] = None

    result = analyze_context(
        system, hardware, network
    )

    cpu = result["affected"]["metrics"]["cpu_percent"]

    assert cpu["count"] == 0
    assert cpu["missing"] == 1

    assert result["affected"]["collector_outcomes"][
        "system"
    ]["failed"] == 1


def test_context_output_limit():
    result = analyze_context(
        *histories(
            make_snapshot(0, slow=True),
            make_snapshot(1, slow=True),
            make_snapshot(2, slow=True),
        ),
        max_context_per_group=1,
    )

    group = result["groups"][0]

    assert group["context_observations"] == 3
    assert group["context_displayed"] == 1
    assert len(group["context"]) == 1


def test_context_empty_history():
    result = analyze_context([], [], [])

    assert result["aligned_snapshots"] == 0
    assert result["incident_groups"] == 0
    assert result["affected"]["snapshots"] == 0
    assert result["unaffected"]["snapshots"] == 0
