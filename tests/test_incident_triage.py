"""Regression tests for incident consolidation and prioritization."""

from datetime import datetime, timedelta, UTC

from analytics.connectivity import PROBES
from analytics.incident_triage import analyze_triage


def make_record(minute, **overrides):
    timestamp = (
        datetime(2026, 12, 16, tzinfo=UTC)
        + timedelta(minutes=minute)
    )

    data = {
        name: {
            "status": "ok",
            field: 5,
        }
        for name, (field, _) in PROBES.items()
    }

    for name, value in overrides.items():
        if value == "failed":
            data[name] = {"status": "failed"}
        else:
            field = PROBES[name][0]
            data[name][field] = value

    return {
        "started_at_utc": timestamp.isoformat(),
        "collector_status": "collected",
        "data": data,
    }


def test_triage_normal_history():
    result = analyze_triage([
        make_record(0),
        make_record(1),
    ])

    assert result["incident_groups"] == 0
    assert result["affected_snapshots"] == 0


def test_triage_isolated_latency():
    result = analyze_triage([
        make_record(0, external_dns=120),
        make_record(1),
    ])

    assert result["incident_groups"] == 1

    group = result["groups"][0]

    assert group["priority"] == "informational"
    assert group["closing_reason"] == "normal_observation"


def test_triage_simultaneous_probes():
    result = analyze_triage([
        make_record(
            0,
            external_dns=120,
            external_ipv6=140,
        ),
        make_record(1),
    ])

    assert result["incident_groups"] == 1
    assert result["individual_probe_episodes"] == 2
    assert result["affected_snapshots"] == 1

    assert result["groups"][0]["priority"] == "watch"


def test_triage_consecutive_different_signals():
    result = analyze_triage([
        make_record(0, external_dns=120),
        make_record(1, external_ipv6=140),
        make_record(2),
    ])

    assert result["incident_groups"] == 1
    assert result["individual_probe_episodes"] == 2

    group = result["groups"][0]

    assert group["affected_snapshots"] == 2
    assert group["priority"] == "watch"


def test_triage_single_failure():
    result = analyze_triage([
        make_record(0, external_dns="failed"),
        make_record(1),
    ])

    assert result["groups"][0]["priority"] == "review"


def test_triage_sustained_failure():
    result = analyze_triage([
        make_record(0, external_dns="failed"),
        make_record(1, external_dns="failed"),
        make_record(2, external_dns="failed"),
    ])

    assert result["incident_groups"] == 1

    group = result["groups"][0]

    assert group["priority"] == "attention"
    assert group["observed_span_seconds"] == 120
    assert group["closing_reason"] == "window_end"


def test_triage_gap_separates_groups():
    result = analyze_triage([
        make_record(0, external_dns="failed"),
        make_record(1, external_dns="failed"),
        make_record(4, external_dns="failed"),
    ])

    assert result["incident_groups"] == 2
    assert result["collection_gaps"] == 1
    assert result["groups_by_priority"]["attention"] == 0

    assert result["groups"][0]["closing_reason"] == (
        "collection_gap"
    )


def test_triage_priority_order_and_limit():
    result = analyze_triage([
        make_record(0, external_dns=120),
        make_record(1),
        make_record(2, external_dns="failed"),
    ], max_groups=1)

    assert result["incident_groups"] == 2
    assert result["groups_displayed"] == 1
    assert result["groups"][0]["priority"] == "review"


def test_triage_missing_collector():
    record = make_record(0)

    record["collector_status"] = "failed"
    record["data"] = None

    result = analyze_triage([record])

    assert result["incident_groups"] == 1
    assert result["groups"][0]["priority"] == "review"
    assert result["groups"][0]["affected_probes"] == [
        "network"
    ]
