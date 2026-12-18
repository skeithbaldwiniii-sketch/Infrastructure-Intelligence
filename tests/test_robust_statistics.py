"""Regression tests for robust statistics and DNS diagnostics."""

import pytest

from analytics.robust import describe_robust
from analytics.dns_diagnostics import analyze_dns


def test_robust_regular_distribution():
    result = describe_robust([1, 2, 3, 4, 5])

    assert result["count"] == 5
    assert result["mean"] == 3
    assert result["median"] == 3
    assert result["mad"] == 1
    assert result["iqr"] == 2
    assert result["p95"] == pytest.approx(4.8)
    assert result["p99"] == pytest.approx(4.96)


def test_robust_extreme_outlier():
    result = describe_robust([0, 0, 0, 3, 983])

    assert result["median"] == 0
    assert result["mean"] == pytest.approx(197.2)
    assert result["maximum"] == 983
    assert result["mad"] == 0
    assert result["mad_is_zero"] is True
    assert result["iqr"] == 3


def test_robust_empty_observations():
    result = describe_robust([None, None])

    assert result["count"] == 0
    assert result["missing"] == 2
    assert result["median"] is None
    assert result["mad"] is None
    assert result["p99"] is None


def test_robust_single_observation():
    result = describe_robust([None, 7])

    assert result["count"] == 1
    assert result["missing"] == 1
    assert result["median"] == 7
    assert result["p99"] == 7
    assert result["mad"] == 0


@pytest.mark.parametrize(
    "invalid",
    [float("nan"), float("inf"), True, "25"],
)
def test_robust_invalid_observation(invalid):
    with pytest.raises(
        ValueError, match="Invalid statistical observation"
    ):
        describe_robust([1, invalid])


def make_record(local=0, external=25):
    return {
        "collector_status": "collected",
        "snapshot_id": "test-snapshot",
        "started_at_utc": "2026-12-16T00:00:00+00:00",
        "data": {
            "local_dns": {
                "status": "ok",
                "query_time_ms": local,
                "stale_answer": False,
            },
            "external_dns": {
                "status": "ok",
                "query_time_ms": external,
                "stale_answer": False,
            },
        },
    }


def test_dns_correct_latency_field_and_zero():
    report = analyze_dns([make_record()])

    local = report["probes"]["local_dns"]
    external = report["probes"]["external_dns"]

    assert local["latency_ms"]["count"] == 1
    assert local["latency_ms"]["median"] == 0
    assert external["latency_ms"]["median"] == 25

    assert report["potential_incident_count"] == 0


def test_dns_failure_and_missing_measurement():
    failed = make_record()

    failed["data"]["external_dns"] = {
        "status": "failed",
        "query_time_ms": None,
    }

    missing = make_record(external=None)

    collector_failed = {
        "collector_status": "failed",
        "data": None,
    }

    report = analyze_dns([
        failed,
        missing,
        collector_failed,
    ])

    external = report["probes"]["external_dns"]

    assert external["observations"] == 3
    assert external["outcomes"]["failed"] == 1
    assert external["outcomes"]["collector_failed"] == 1
    assert external["outcomes"]["ok"] == 1

    assert external["success_rate_percent"] == 50
    assert external["successful_queries_without_latency"] == 1

    assert external["latency_ms"]["count"] == 0

    assert report["potential_incident_count"] == 3


def test_dns_incident_output_limit():
    records = [
        make_record(local=983)
        for _ in range(12)
    ]

    report = analyze_dns(
        records,
        max_incidents=2,
    )

    assert report["potential_incident_count"] == 12
    assert report["incidents_displayed"] == 2
    assert len(report["incidents"]) == 2

    assert (
        report["probes"]["local_dns"]["slow_queries"]
        == 12
    )

    assert "local_dns_slow" in (
        report["incidents"][0]["reasons"]
    )
