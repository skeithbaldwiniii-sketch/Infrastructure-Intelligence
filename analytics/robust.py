"""Robust descriptive statistics for infrastructure measurements."""

import math

from statistics import fmean, median


def percentile(ordered, probability):
    """Linearly interpolated percentile of sorted observations."""

    if not 0 <= probability <= 1:
        raise ValueError("Probability must be between 0 and 1")

    if not ordered:
        return None

    position = (len(ordered) - 1) * probability

    lower = math.floor(position)
    upper = math.ceil(position)

    if lower == upper:
        return ordered[lower]

    weight = position - lower

    return (
        ordered[lower]
        + weight * (ordered[upper] - ordered[lower])
    )


def describe_robust(values):
    """Describe finite observations without assuming normality."""

    samples = []
    missing = 0

    for value in values:
        if value is None:
            missing += 1
            continue

        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid statistical observation")

        samples.append(value)

    samples.sort()

    result = {
        "count": len(samples),
        "missing": missing,
        "mean": None,
        "median": None,
        "minimum": None,
        "maximum": None,
        "mad": None,
        "iqr": None,
        "p25": None,
        "p75": None,
        "p90": None,
        "p95": None,
        "p99": None,
        "mad_is_zero": None,
    }

    if not samples:
        return result

    center = median(samples)

    mad = median([
        abs(value - center)
        for value in samples
    ])

    p25 = percentile(samples, 0.25)
    p75 = percentile(samples, 0.75)

    result.update({
        "mean": fmean(samples),
        "median": center,
        "minimum": samples[0],
        "maximum": samples[-1],
        "mad": mad,
        "iqr": p75 - p25,
        "p25": p25,
        "p75": p75,
        "p90": percentile(samples, 0.90),
        "p95": percentile(samples, 0.95),
        "p99": percentile(samples, 0.99),
        "mad_is_zero": mad == 0,
    })

    return result
