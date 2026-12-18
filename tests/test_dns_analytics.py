"""Regression tests for DNS historical analytics."""

import pytest

from analytics.dns import summarize_probe


def dns_row(
    status="ok",
    latency=10,
    stale=False,
    code="NOERROR",
):
    return {
        "collector_status": "collected",
        "data": {
            "local_dns": {
                "status": status,
                "query_time_ms": latency,
                "stale_answer": stale,
                "response_code": code,
            }
        },
    }


def test_dns_mixed_outcomes():
    rows = [
        dns_row(),
        dns_row(stale=True),
        dns_row("failed", 25, False, "SERVFAIL"),
        dns_row("unknown", None, None, None),
        {"collector_status": "failed", "data": None},
    ]

    report = summarize_probe(rows, "local_dns")

    assert report["outcomes"] == {
        "ok": 2,
        "failed": 1,
        "unknown": 1,
        "collector_failed": 1,
    }

    assert report["success_rate_percent"] == pytest.approx(
        200 / 3
    )

    assert report["known_outcome_coverage_percent"] == 60
    assert report["stale_signal_rate_percent"] == 50

    assert report["response_codes"] == {
        "NOERROR": 2,
        "SERVFAIL": 1,
    }


def test_dns_zero_latency():
    rows = [
        dns_row(latency=0),
        dns_row(latency=10),
    ]

    report = summarize_probe(rows, "local_dns")
    latency = report["successful_response_latency_ms"]

    assert latency["samples"] == 2
    assert latency["minimum"] == 0
    assert latency["mean"] == 5


def test_dns_failed_latency_excluded():
    rows = [
        dns_row(latency=10),
        dns_row("failed", 100, False, "SERVFAIL"),
    ]

    report = summarize_probe(rows, "local_dns")
    latency = report["successful_response_latency_ms"]

    assert latency["samples"] == 1
    assert latency["missing"] == 1
    assert latency["mean"] == 10


def test_dns_empty_history():
    report = summarize_probe([], "local_dns")

    assert report["observations"] == 0
    assert report["success_rate_percent"] is None
    assert report["stale_signal_rate_percent"] is None
    assert report["known_outcome_coverage_percent"] is None


def test_dns_unknown_stale_signal():
    report = summarize_probe(
        [dns_row(stale=None)], "local_dns"
    )

    assert report["successful_response_stale_signals"][
        "unknown"
    ] == 1

    assert report["stale_signal_rate_percent"] is None


def test_dns_unknown_outcome():
    report = summarize_probe(
        [dns_row("unknown", None, None, None)],
        "local_dns",
    )

    assert report["success_rate_percent"] is None
    assert report["known_outcome_coverage_percent"] == 0


def test_dns_invalid_status():
    with pytest.raises(ValueError):
        summarize_probe(
            [dns_row(status="invalid")], "local_dns"
        )
