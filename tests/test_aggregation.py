"""Regression tests for mergeable telemetry statistics."""

import statistics

import pytest

from analytics.aggregation import (
    empty_moments,
    update_moments,
    merge_moments,
    finalize_moments,
    hour_boundary,
)


def accumulate(values):
    state = empty_moments()

    for value in values:
        update_moments(state, value)

    return state


def test_online_moments():
    values = [10, 20, 30, 40]
    result = finalize_moments(accumulate(values))

    assert result["count"] == 4
    assert result["mean"] == statistics.mean(values)
    assert result["minimum"] == 10
    assert result["maximum"] == 40

    assert result["population_variance"] == pytest.approx(
        statistics.pvariance(values)
    )


def test_merge_unequal_sample_counts():
    first = accumulate([10])
    second = accumulate([20, 30, 40])

    merged = finalize_moments(
        merge_moments(first, second)
    )

    assert merged["count"] == 4
    assert merged["mean"] == 25

    assert merged["population_variance"] == pytest.approx(
        statistics.pvariance([10, 20, 30, 40])
    )


def test_missing_measurements():
    result = finalize_moments(
        accumulate([None, 0, 10, None])
    )

    assert result["count"] == 2
    assert result["missing"] == 2
    assert result["mean"] == 5
    assert result["minimum"] == 0


def test_empty_moments():
    result = finalize_moments(empty_moments())

    assert result["count"] == 0
    assert result["mean"] is None
    assert result["population_variance"] is None


def test_merge_missing_only_bucket():
    first = accumulate([None, None])
    second = accumulate([10, 20])

    merged = merge_moments(first, second)

    assert merged["count"] == 2
    assert merged["missing"] == 2
    assert merged["mean"] == 15


def test_merge_two_empty_buckets():
    first = accumulate([None])
    second = accumulate([None, None])

    merged = merge_moments(first, second)

    assert merged["count"] == 0
    assert merged["missing"] == 3
    assert merged["mean"] is None


@pytest.mark.parametrize(
    "value", [True, float("nan"), float("inf"), "10"]
)
def test_invalid_measurement(value):
    with pytest.raises(ValueError):
        accumulate([value])


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-16T00:30:00+00:00",
        "2026-12-16T00:00:00",
        "2026-12-16T00:00:00-05:00",
    ],
)
def test_invalid_hour_boundary(value):
    with pytest.raises(ValueError):
        hour_boundary(value)
