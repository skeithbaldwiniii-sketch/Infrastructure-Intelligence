"""Regression tests for connectivity correlation analysis."""

import pytest

from analytics.connectivity import (
    analyze_connectivity,
    valid_latency,
    summarize_pair,
)


def make_record(dns=27, ipv6=25):
    return {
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


def test_connectivity_co_occurrence():
    records = [
        make_record(120, 140),
        make_record(130, 150),
        make_record(125, 25),
        make_record(27, 130),
        make_record(27, 25),
        make_record(31, 24),
    ]

    result = analyze_connectivity(records)

    pair = result["co_occurrences"][
        "external_dns__external_ipv6"
    ]

    assert pair["paired_observations"] == 6
    assert pair["both_slow"] == 2
    assert pair["first_only_slow"] == 1
    assert pair["second_only_slow"] == 1
    assert pair["neither_slow"] == 2

    assert pair[
        "second_slow_when_first_slow_percent"
    ] == pytest.approx(200 / 3)

    assert pair[
        "second_slow_when_first_normal_percent"
    ] == pytest.approx(100 / 3)


def test_connectivity_failed_probe_excluded():
    record = make_record()

    record["data"]["external_dns"] = {
        "status": "failed",
        "query_time_ms": None,
    }

    result = analyze_connectivity([record])

    dns = result["probes"]["external_dns"]

    assert dns["outcomes"]["failed"] == 1
    assert dns["success_rate_percent"] == 0
    assert dns["valid_latency_samples"] == 0

    pair = result["co_occurrences"][
        "external_dns__external_ipv6"
    ]

    assert pair["excluded"] == 1
    assert pair["paired_observations"] == 0


def test_connectivity_missing_measurement():
    result = analyze_connectivity([
        make_record(dns=None)
    ])

    dns = result["probes"]["external_dns"]

    assert dns["outcomes"]["ok"] == 1
    assert dns["successful_without_latency"] == 1
    assert dns["latency_ms"]["count"] == 0


def test_connectivity_collector_failure():
    result = analyze_connectivity([{
        "collector_status": "failed",
        "data": None,
    }])

    for probe in result["probes"].values():
        assert probe["outcomes"]["collector_failed"] == 1
        assert probe["success_rate_percent"] is None
        assert probe["known_outcome_coverage_percent"] == 0


def test_connectivity_zero_and_threshold():
    result = analyze_connectivity([
        make_record(dns=100, ipv6=100)
    ])

    local = result["probes"]["local_dns"]
    external = result["probes"]["external_dns"]

    assert local["latency_ms"]["median"] == 0
    assert local["valid_latency_samples"] == 1
    assert external["slow_observations"] == 1

    for value in (True, -1, float("nan"), "25"):
        assert valid_latency({
            "status": "ok",
            "latency_ms": value,
        }, "latency_ms") is None


def test_connectivity_empty_comparison():
    result = summarize_pair([], "first", "second")

    assert result["paired_observations"] == 0
    assert result["paired_coverage_percent"] is None

    assert result[
        "second_slow_when_first_slow_percent"
    ] is None
