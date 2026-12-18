"""Read-only adaptive resource anomaly detection in shadow mode."""

import socket
import argparse
import json
import math

from collections import defaultdict
from datetime import datetime, timedelta, UTC

from analytics.aggregation import hour_boundary
from analytics.history import query_history
from analytics.robust import describe_robust


METRICS = {
    "cpu_percent": ("system", 10.0),
    "memory_percent": ("system", 5.0),
    "temperature_c": ("host_health", 5.0),
}

LOOKBACK_HOURS = 48
MIN_HOURS = 24
MIN_SAMPLES = 30
MAD_MULTIPLIER = 6.0
MAD_SCALE = 1.4826


def metric_value(record, metric):
    if record.get("collector_status") != "collected":
        return None

    data = record.get("data")

    if not isinstance(data, dict):
        return None

    if metric == "temperature_c":
        data = data.get("hardware")

        if not isinstance(data, dict):
            return None

    value = data.get(metric)

    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
    ):
        return None

    if metric.endswith("_percent") and not 0 <= value <= 100:
        return None

    return value


def evaluate_metric(
    records,
    *,
    metric,
    end,
    min_hours=MIN_HOURS,
    min_samples=MIN_SAMPLES,
):
    if metric not in METRICS:
        raise ValueError("Unsupported adaptive metric")

    if type(min_hours) is not int or not 1 <= min_hours <= LOOKBACK_HOURS:
        raise ValueError("Invalid minimum hours")

    if type(min_samples) is not int or min_samples < 1:
        raise ValueError("Invalid minimum sample count")

    evaluation_end = hour_boundary(end)
    evaluation_start = evaluation_end - timedelta(hours=1)
    training_start = evaluation_start - timedelta(
        hours=LOOKBACK_HOURS
    )

    _, minimum_deviation = METRICS[metric]

    hourly = defaultdict(list)
    evaluation = []

    previous = None
    identities = set()
    hostnames = set()

    for record in records:
        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("Observation timestamp must be UTC")

        if previous is not None and timestamp <= previous:
            raise ValueError("Observations must be chronological")

        previous = timestamp

        if not training_start <= timestamp < evaluation_end:
            raise ValueError("Observation outside adaptive window")

        identity = record["snapshot_id"]

        if identity in identities:
            raise ValueError("Duplicate snapshot identity")

        identities.add(identity)
        hostnames.add(record["hostname"])

        if len(hostnames) > 1:
            raise ValueError("Mixed hostnames")

        value = metric_value(record, metric)

        if timestamp < evaluation_start:
            hour = timestamp.replace(
                minute=0, second=0, microsecond=0
            )

            if value is not None:
                hourly[hour].append(value)
        else:
            evaluation.append({
                "snapshot_id": identity,
                "started_at_utc": timestamp.isoformat(),
                "value": value,
            })

    qualifying = [
        values for values in hourly.values()
        if len(values) >= min_samples
    ]

    training = [
        value
        for values in qualifying
        for value in values
    ]

    baseline = describe_robust(training)

    evaluated = describe_robust([
        item["value"] for item in evaluation
    ])

    ready = len(qualifying) >= min_hours

    observed_slots = {
        datetime.fromisoformat(
            item["started_at_utc"]
        ).replace(second=0, microsecond=0)
        for item in evaluation
    }

    valid_slots = {
        datetime.fromisoformat(
            item["started_at_utc"]
        ).replace(second=0, microsecond=0)
        for item in evaluation
        if item["value"] is not None
    }

    if not ready:
        evaluation_status = "baseline_not_ready"
    elif not valid_slots:
        evaluation_status = "no_valid_data"
    elif len(valid_slots) < 60:
        evaluation_status = "partial_coverage"
    else:
        evaluation_status = "complete_coverage"

    threshold = None
    anomalies = []

    if ready:
        deviation = max(
            MAD_MULTIPLIER * MAD_SCALE * baseline["mad"],
            minimum_deviation,
        )

        threshold = baseline["median"] + deviation

        anomalies = [
            item for item in evaluation
            if item["value"] is not None
            and item["value"] >= threshold
        ]

    return {
        "metric": metric,
        "mode": "shadow",
        "status": (
            "ready" if ready
            else "provisional" if training
            else "unavailable"
        ),
        "training_start_utc": training_start.isoformat(),
        "training_end_utc": evaluation_start.isoformat(),
        "evaluation_start_utc": evaluation_start.isoformat(),
        "evaluation_end_utc": evaluation_end.isoformat(),
        "qualifying_hours": len(qualifying),
        "required_qualifying_hours": min_hours,
        "minimum_samples_per_hour": min_samples,
        "baseline": baseline,
        "evaluation": evaluated,
        "evaluation_status": evaluation_status,
        "evaluation_coverage": {
            "expected_minute_slots": 60,
            "observed_minute_slots": len(observed_slots),
            "valid_minute_slots": len(valid_slots),
            "missing_valid_minute_slots": (
                60 - len(valid_slots)
            ),
            "valid_minute_coverage_percent": (
                100 * len(valid_slots) / 60
            ),
        },
        "minimum_deviation": minimum_deviation,
        "upper_threshold": threshold,
        "anomaly_count": (
            len(anomalies)
            if ready and valid_slots else None
        ),
        "anomalies": anomalies[:10],
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--end", required=True)
    args = parser.parse_args()

    end = hour_boundary(args.end)

    if end > datetime.now(UTC) - timedelta(minutes=2):
        parser.error("Evaluation window must be settled")

    start = end - timedelta(hours=LOOKBACK_HOURS + 1)

    histories = {}

    for collector in ("system", "host_health"):
        report = query_history(
            collector,
            hostname=args.hostname,
            start=start.isoformat(),
            end=end.isoformat(),
            limit=10000,
        )

        if report["truncated"]:
            raise RuntimeError(
                f"Incomplete adaptive history: {collector}"
            )

        histories[collector] = report["records"]

    result = {
        "adaptive_version": 1,
        "hostname": args.hostname,
        "mode": "shadow",
        "metrics": {
            name: evaluate_metric(
                histories[collector],
                metric=name,
                end=end.isoformat(),
            )
            for name, (collector, _) in METRICS.items()
        },
    }

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
