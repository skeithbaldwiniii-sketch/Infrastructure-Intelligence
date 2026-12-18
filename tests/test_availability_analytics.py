"""Regression tests for service and collection analytics."""

from analytics.availability import (
    summarize_service,
    summarize_collection,
)


def observation(
    active="active",
    loaded="loaded",
    error=None,
    timestamp="2026-12-16T00:30:00+00:00",
    snapshot_status="complete",
):
    return {
        "started_at_utc": timestamp,
        "snapshot_status": snapshot_status,
        "snapshot_duration": 3.3,
        "collector_status": "collected",
        "data": {
            "services": {
                "ssh.service": {
                    "active_state": active,
                    "load_state": loaded,
                    "error": error,
                }
            }
        },
    }


def test_service_mixed_outcomes():
    rows = [
        observation(),
        observation(active="inactive"),
        observation(error="Command failed"),
        {"collector_status": "failed", "data": None},
        {
            "collector_status": "collected",
            "data": {"services": {}},
        },
    ]

    report = summarize_service(
        rows, "ssh.service", "active"
    )

    assert report["outcomes"] == {
        "expected": 1,
        "unexpected": 1,
        "unknown": 1,
        "service_missing": 1,
        "collector_failed": 1,
    }

    assert report["expected_state_rate_percent"] == 50
    assert report["known_outcome_coverage_percent"] == 40
    assert report["latest_outcome"] == "service_missing"


def test_intentionally_inactive_service():
    report = summarize_service(
        [observation(active="inactive")],
        "ssh.service",
        "inactive",
    )

    assert report["expected_state_rate_percent"] == 100


def test_unloaded_service_is_unexpected():
    report = summarize_service(
        [observation(loaded="not-found")],
        "ssh.service",
        "active",
    )

    assert report["outcomes"]["unexpected"] == 1
    assert report["expected_state_rate_percent"] == 0


def test_service_empty_history():
    report = summarize_service(
        [], "ssh.service", "active"
    )

    assert report["observations"] == 0
    assert report["expected_state_rate_percent"] is None
    assert report["known_outcome_coverage_percent"] is None
    assert report["latest_outcome"] is None


def test_collection_gaps_and_outcomes():
    rows = [
        observation(),
        observation(
            timestamp="2026-12-16T00:31:00+00:00",
            snapshot_status="partial",
        ),
        observation(
            timestamp="2026-12-16T00:35:00+00:00",
            snapshot_status="failed",
        ),
    ]

    report = summarize_collection(rows)

    assert report["recorded_snapshots"] == 3
    assert report["snapshot_statuses"] == {
        "complete": 1,
        "partial": 1,
        "failed": 1,
    }
    assert report["gap_count"] == 1
    assert report["gaps"][0]["elapsed_seconds"] == 240
    assert report["interval_seconds"]["mean"] == 150


def test_collection_empty_history():
    report = summarize_collection([])

    assert report["recorded_snapshots"] == 0
    assert report["gap_count"] == 0
    assert report["recorded_completion_rate_percent"] is None
    assert report["collection_duration_seconds"]["mean"] is None


def test_collection_duplicate_timestamp():
    report = summarize_collection([
        observation(),
        observation(),
    ])

    assert report["nonpositive_intervals"] == 1
    assert report["interval_seconds"]["samples"] == 0
    assert report["gap_count"] == 0
