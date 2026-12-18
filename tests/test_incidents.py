"""Regression tests for connectivity incident detection."""

import pytest

from datetime import datetime, timedelta, UTC

from analytics.incidents import analyze_incidents


def make_record(minute, dns=27, ipv6=25):
    timestamp = (
        datetime(2026, 12, 16, tzinfo=UTC)
        + timedelta(minutes=minute)
    )

    return {
        "started_at_utc": timestamp.isoformat(),
        "collector_status": "collected",
        "data": {
            "local_dns": {
                "status": "ok",
                "query_time_ms": 0,
            },
            "external_dns": {
                "status": "ok",
                "query_time_ms": dns,
            },
            "gateway": {
                "status": "ok",
                "latency_avg_ms": 8,
            },
            "external_ipv4": {
                "status": "ok",
                "latency_ms": 25,
            },
            "external_ipv6": {
                "status": "ok",
                "latency_ms": ipv6,
            },
        },
    }


def test_incidents_normal_observations():
    report = analyze_incidents([
        make_record(0),
        make_record(1),
    ])

    assert report["total_episodes"] == 0
    assert report["affected_snapshots"] == 0


def test_incidents_consecutive_latency():
    report = analyze_incidents([
        make_record(0),
        make_record(1, dns=100),
        make_record(2, dns=140),
        make_record(3, dns=120),
        make_record(4),
    ])

    assert report["total_episodes"] == 1

    event = report["episodes"][0]

    assert event["observations"] == 3
    assert event["observed_span_seconds"] == 120
    assert event["peak_latency_ms"] == 140
    assert event["pattern"] == "consecutive"


def test_incidents_normal_breaks_sequence():
    report = analyze_incidents([
        make_record(0, dns=120),
        make_record(1),
        make_record(2, dns=130),
    ])

    assert report["total_episodes"] == 2
    assert report["episodes_by_pattern"] == {
        "isolated": 2
    }


def test_incidents_collection_gap_breaks_sequence():
    report = analyze_incidents([
        make_record(0, dns=120),
        make_record(3, dns=130),
    ])

    assert report["collection_gaps"] == 1
    assert report["total_episodes"] == 2


def test_incidents_failure_distinct_from_latency():
    failure = make_record(1)

    failure["data"]["external_dns"] = {
        "status": "failed",
        "query_time_ms": None,
    }

    report = analyze_incidents([
        make_record(0, dns=120),
        failure,
        make_record(2, dns=130),
    ])

    assert report["total_episodes"] == 3

    assert report["episodes_by_type"] == {
        "elevated_latency": 2,
        "probe_failed": 1,
    }


def test_incidents_collector_unavailable():
    record = make_record(0)
    record["collector_status"] = "failed"
    record["data"] = None

    report = analyze_incidents([record])

    assert report["total_episodes"] == 1

    event = report["episodes"][0]

    assert event["probe"] == "network"
    assert event["event_type"] == "collector_unavailable"


def test_incidents_simultaneous_signals():
    report = analyze_incidents([
        make_record(0, dns=120, ipv6=140),
        make_record(1),
    ])

    assert report["affected_snapshots"] == 1
    assert report["total_episodes"] == 2


def test_incidents_output_limit():
    report = analyze_incidents([
        make_record(0, dns=120, ipv6=140),
    ], max_incidents=1)

    assert report["total_episodes"] == 2
    assert report["episodes_displayed"] == 1


def test_incidents_rejects_unordered_records():
    with pytest.raises(
        ValueError, match="chronological"
    ):
        analyze_incidents([
            make_record(1),
            make_record(0),
        ])


def test_incidents_missing_latency():
    report = analyze_incidents([
        make_record(0, dns=None),
    ])

    assert report["total_episodes"] == 1

    assert report["episodes"][0]["event_type"] == (
        "latency_unavailable"
    )
