"""Regression tests for daily hardware aggregation."""

import statistics

from datetime import datetime, UTC

import pytest

from analytics import hardware_daily
from analytics.hardware_aggregation import (
    summarize_hardware,
    THROTTLE_FLAGS,
)


def row(temperature=40, active="active", historical=False):
    flags = dict.fromkeys(THROTTLE_FLAGS, False)
    flags["undervoltage_occurred"] = historical

    return {
        "collector_status": "collected",
        "data": {
            "hardware": {
                "temperature_c": temperature,
                "throttle_flags": flags,
                "errors": {},
            },
            "services": {
                "ssh.service": {
                    "active_state": active,
                    "load_state": "loaded",
                    "error": None,
                },
            },
        },
    }


def test_daily_hardware_weighted_temperature():
    first = summarize_hardware([row(38)])
    second = summarize_hardware([
        row(40), row(42), row(44)
    ])

    report = hardware_daily.rollup_hardware([
        first, second
    ])

    temperature = report["temperature_c"]

    assert report["snapshots"] == 4
    assert temperature["count"] == 4
    assert temperature["mean"] == 41
    assert temperature["minimum"] == 38
    assert temperature["maximum"] == 44

    assert temperature["population_variance"] == pytest.approx(
        statistics.pvariance([38, 40, 42, 44])
    )


def test_daily_hardware_service_outcomes():
    first = summarize_hardware([
        row(historical=True),
        row(historical=True),
    ])

    second = summarize_hardware([
        {"collector_status": "failed", "data": None},
        row(active="inactive"),
    ])

    empty = summarize_hardware([])

    report = hardware_daily.rollup_hardware([
        first, second, empty
    ])

    ssh = report["services"]["ssh.service"]

    assert ssh["observations"] == 4
    assert ssh["outcomes"]["expected"] == 2
    assert ssh["outcomes"]["unexpected"] == 1
    assert ssh["outcomes"]["collector_failed"] == 1

    assert ssh["expected_state_rate_percent"] == pytest.approx(
        200 / 3
    )

    assert ssh["known_outcome_coverage_percent"] == 75
    assert ssh["latest_outcome"] == "unexpected"

    assert report["host_health_collector_failures"] == 1
    assert report["temperature_c"]["missing"] == 1

    flags = report["throttle_flag_observations"]

    assert flags["undervoltage_occurred"]["true"] == 2
    assert flags["undervoltage_now"]["true"] == 0
    assert flags["undervoltage_now"]["unknown"] == 1

    assert report["hours_with_snapshots"] == 2
    assert report["hours_without_snapshots"] == 1


def test_daily_hardware_empty():
    report = hardware_daily.rollup_hardware([
        summarize_hardware([]),
        summarize_hardware([]),
    ])

    assert report["snapshots"] == 0
    assert report["hours_without_snapshots"] == 2
    assert report["temperature_c"]["mean"] is None

    ssh = report["services"]["ssh.service"]

    assert ssh["latest_outcome"] is None
    assert ssh["expected_state_rate_percent"] is None
    assert ssh["known_outcome_coverage_percent"] is None


def test_daily_hardware_rejects_policy_mismatch():
    first = summarize_hardware([row()])
    second = summarize_hardware([row()])

    second["services"]["ssh.service"][
        "expected_state"
    ] = "inactive"

    with pytest.raises(ValueError, match="expectation mismatch"):
        hardware_daily.rollup_hardware([first, second])


def test_daily_hardware_excludes_open_hour(monkeypatch):
    def hourly(**options):
        assert options["start"] == "2026-12-16T00:00:00+00:00"
        assert options["end"] == "2026-12-16T01:00:00+00:00"

        return {
            "hostname": "test-host",
            "buckets": [summarize_hardware([row()])],
        }

    monkeypatch.setattr(
        hardware_daily,
        "summarize_hourly_hardware",
        hourly,
    )

    report = hardware_daily.summarize_daily_hardware(
        day="2026-12-16",
        now=datetime(2026, 12, 16, 1, 30, tzinfo=UTC),
    )

    assert report["calendar_day_closed"] is False
    assert report["hours_included"] == 1
    assert report["hours_not_yet_included"] == 23


def test_daily_hardware_no_completed_hours():
    with pytest.raises(ValueError, match="no completed hours"):
        hardware_daily.summarize_daily_hardware(
            day="2026-12-16",
            now=datetime(2026, 12, 16, 0, 30, tzinfo=UTC),
        )
