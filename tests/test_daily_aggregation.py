"""Regression tests for daily statistical rollups."""

import statistics

from datetime import datetime, timedelta, UTC

import pytest

from analytics import daily
from analytics.aggregation import (
    new_bucket,
    update_moments,
)


def make_bucket(hour, values):
    start = datetime(
        2026, 12, 16, hour, tzinfo=UTC
    )

    bucket = new_bucket(start)

    for value in values:
        bucket["snapshots"] += 1

        status = (
            "partial" if value is None else "complete"
        )

        bucket["snapshot_statuses"][status] += 1

        if value is None:
            bucket["system_collector_failures"] += 1

        for state in bucket["metrics"].values():
            update_moments(state, value)

    return bucket


def test_daily_rollup_unequal_sample_counts():
    first = make_bucket(0, [10])
    second = make_bucket(1, [20, 30, 40])

    report = daily.rollup_hourly([first, second])

    cpu = report["metrics"]["cpu_percent"]

    assert report["source_snapshots"] == 4
    assert report["hours_included"] == 2
    assert report["hours_with_snapshots"] == 2

    assert cpu["count"] == 4
    assert cpu["mean"] == 25
    assert cpu["minimum"] == 10
    assert cpu["maximum"] == 40

    assert cpu["population_variance"] == pytest.approx(
        statistics.pvariance([10, 20, 30, 40])
    )


def test_daily_rollup_missing_and_empty_hours():
    first = make_bucket(0, [None, 10, 20])
    second = make_bucket(1, [])

    report = daily.rollup_hourly([first, second])

    cpu = report["metrics"]["cpu_percent"]

    assert report["source_snapshots"] == 3
    assert report["hours_with_snapshots"] == 1
    assert report["hours_without_snapshots"] == 1
    assert report["system_collector_failures"] == 1

    assert report["snapshot_statuses"] == {
        "complete": 2,
        "partial": 1,
        "failed": 0,
    }

    assert cpu["count"] == 2
    assert cpu["missing"] == 1
    assert cpu["mean"] == 15


def test_daily_open_day_excludes_open_hour(monkeypatch):
    def hourly(**options):
        assert options["start"] == (
            "2026-12-16T00:00:00+00:00"
        )

        assert options["end"] == (
            "2026-12-16T01:00:00+00:00"
        )

        return {
            "hostname": "test-host",
            "buckets": [make_bucket(0, [10])],
        }

    monkeypatch.setattr(
        daily, "summarize_hourly", hourly
    )

    report = daily.summarize_daily(
        day="2026-12-16",
        hostname="test-host",
        now=datetime(
            2026, 12, 16, 1, 30, tzinfo=UTC
        ),
    )

    assert report["calendar_day_closed"] is False
    assert report["hours_included"] == 1
    assert report["hours_not_yet_included"] == 23


@pytest.mark.parametrize(
    "day",
    ["2026-12-16", "2026-12-17"],
)
def test_daily_no_completed_hours(day):
    with pytest.raises(
        ValueError, match="no completed hours"
    ):
        daily.summarize_daily(
            day=day,
            now=datetime(
                2026, 12, 16, 0, 30, tzinfo=UTC
            ),
        )
