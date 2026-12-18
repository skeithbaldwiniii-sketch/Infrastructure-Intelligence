"""Rolling statistical baselines from verified hourly aggregates."""

import argparse
import json

from datetime import timedelta
from pathlib import Path

from analytics.aggregation import hour_boundary
from analytics.daily import rollup_hourly
from analytics.hardware_daily import rollup_hardware
from analytics.dns_aggregation import rollup_dns
from analytics.network_aggregation import rollup_network

from scripts import production_archive
from scripts.aggregate_archive import read_hours
from scripts.maintenance_lock import maintenance_lock


DEFAULT_LOOKBACK_HOURS = 168
DEFAULT_MIN_HOURS = 24
DEFAULT_MIN_SAMPLES = 30

SYSTEM_METRICS = (
    "cpu_percent",
    "memory_percent",
    "memory_used_bytes",
    "memory_available_bytes",
    "disk_percent",
    "disk_free_bytes",
    "swap_percent",
)


def metric_moments(categories):
    """Extract supported statistical distributions."""

    metrics = {
        name: categories["system"]["metrics"][name]
        for name in SYSTEM_METRICS
    }

    metrics["temperature_c"] = (
        categories["hardware"]["temperature_c"]
    )

    for probe in ("local_dns", "external_dns"):
        metrics[f"{probe}_latency_ms"] = (
            categories["dns"]["probes"][probe]["latency_ms"]
        )

    for interface in ("wlan0", "tailscale0"):
        category = categories[f"network_{interface}"]

        for direction in ("download", "upload"):
            name = f"{direction}_bps"

            metrics[f"{interface}_{name}"] = category[name]

    return metrics


def build_baseline(
    hours,
    *,
    hostname,
    end=None,
    lookback_hours=DEFAULT_LOOKBACK_HOURS,
    min_hours=DEFAULT_MIN_HOURS,
    min_samples=DEFAULT_MIN_SAMPLES,
):
    """Construct descriptive baselines without future observations."""

    if type(lookback_hours) is not int or not 1 <= lookback_hours <= 744:
        raise ValueError("Invalid baseline lookback")

    if type(min_hours) is not int or not 1 <= min_hours <= lookback_hours:
        raise ValueError("Invalid minimum qualifying hours")

    if type(min_samples) is not int or min_samples < 1:
        raise ValueError("Invalid minimum hourly sample count")

    available = sorted(
        (
            hour for hour in hours
            if hour["hostname"] == hostname
        ),
        key=lambda hour: hour["start_utc"],
    )

    if not available:
        raise RuntimeError("No baseline history available")

    cutoff = hour_boundary(
        end if end is not None
        else available[-1]["end_utc"]
    )

    start = cutoff - timedelta(hours=lookback_hours)

    selected = [
        hour for hour in available
        if (
            start.isoformat() <= hour["start_utc"]
            and hour["end_utc"] <= cutoff.isoformat()
        )
    ]

    if not selected:
        raise RuntimeError("No archived hours in baseline window")

    identities = [
        hour["start_utc"] for hour in selected
    ]

    if len(set(identities)) != len(identities):
        raise RuntimeError("Duplicate baseline hours")

    categories = {
        "system": rollup_hourly([
            hour["categories"]["system"]
            for hour in selected
        ]),
        "hardware": rollup_hardware([
            hour["categories"]["hardware"]
            for hour in selected
        ]),
        "dns": rollup_dns([
            hour["categories"]["dns"]
            for hour in selected
        ]),
    }

    for interface in ("wlan0", "tailscale0"):
        name = f"network_{interface}"

        categories[name] = rollup_network([
            hour["categories"][name]
            for hour in selected
        ])

    merged = metric_moments(categories)

    hourly = [
        metric_moments(hour["categories"])
        for hour in selected
    ]

    metrics = {}

    for name, statistics in merged.items():
        qualifying = sum(
            hour[name]["count"] >= min_samples
            for hour in hourly
        )

        observed = sum(
            hour[name]["count"] > 0
            for hour in hourly
        )

        if statistics["count"] == 0:
            status = "unavailable"
        elif qualifying < min_hours:
            status = "provisional"
        else:
            status = "ready"

        metrics[name] = {
            **statistics,
            "status": status,
            "hours_with_measurements": observed,
            "qualifying_hours": qualifying,
            "required_qualifying_hours": min_hours,
            "sample_basis": (
                "valid_network_intervals"
                if name.endswith("_bps")
                else "valid_measurements"
            ),
        }

    return {
        "hostname": hostname,
        "baseline_version": 1,
        "requested_start_utc": start.isoformat(),
        "requested_end_utc": cutoff.isoformat(),
        "actual_start_utc": selected[0]["start_utc"],
        "actual_end_utc": selected[-1]["end_utc"],
        "lookback_hours": lookback_hours,
        "archived_hours": len(selected),
        "hours_without_archive": (
            lookback_hours - len(selected)
        ),
        "source_snapshots": sum(
            hour["source_snapshots"]
            for hour in selected
        ),
        "minimum_qualifying_hours": min_hours,
        "minimum_samples_per_hour": min_samples,
        "ready_metrics": sum(
            item["status"] == "ready"
            for item in metrics.values()
        ),
        "metrics": metrics,
    }


def summarize_baseline(
    *,
    end=None,
    lookback_hours=DEFAULT_LOOKBACK_HOURS,
    min_hours=DEFAULT_MIN_HOURS,
    min_samples=DEFAULT_MIN_SAMPLES,
):
    root = Path(production_archive.ARCHIVE_ROOT)
    archive = root / "aggregates.sqlite3"

    with maintenance_lock(root):
        production_archive.check_archive_files(
            root, archive
        )

        hours = read_hours(archive)

        production_archive.verify_archive_sequence(hours)

    return build_baseline(
        hours,
        hostname=production_archive.HOSTNAME,
        end=end,
        lookback_hours=lookback_hours,
        min_hours=min_hours,
        min_samples=min_samples,
    )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--end")
    parser.add_argument(
        "--lookback-hours",
        type=int,
        default=DEFAULT_LOOKBACK_HOURS,
    )
    parser.add_argument(
        "--min-hours",
        type=int,
        default=DEFAULT_MIN_HOURS,
    )
    parser.add_argument(
        "--min-samples",
        type=int,
        default=DEFAULT_MIN_SAMPLES,
    )

    args = parser.parse_args()

    report = summarize_baseline(
        end=args.end,
        lookback_hours=args.lookback_hours,
        min_hours=args.min_hours,
        min_samples=args.min_samples,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
