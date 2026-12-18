"""Independent hardware and service health diagnostics."""

import socket
import argparse
import json
import math

from collections import Counter

from analytics.availability import EXPECTED_STATES
from analytics.history import query_history
from analytics.robust import describe_robust


CURRENT_FLAGS = (
    "frequency_capped_now",
    "soft_temperature_limit_now",
    "throttled_now",
    "undervoltage_now",
)

HISTORICAL_FLAGS = (
    "frequency_capping_occurred",
    "soft_temperature_limit_occurred",
    "throttling_occurred",
    "undervoltage_occurred",
)


def analyze_host_health(
    records,
    *,
    temperature_warning=70,
    max_events=10,
):
    if (
        type(temperature_warning) not in (int, float)
        or not math.isfinite(temperature_warning)
        or temperature_warning <= 0
    ):
        raise ValueError("Invalid temperature threshold")

    if type(max_events) is not int or max_events < 0:
        raise ValueError("Invalid event limit")

    temperatures = []
    collector_outcomes = Counter()
    signal_counts = Counter()

    services = {
        name: Counter()
        for name in EXPECTED_STATES
    }

    flags = {
        name: Counter()
        for name in CURRENT_FLAGS + HISTORICAL_FLAGS
    }

    events = []
    affected = 0
    total = 0

    for record in records:
        total += 1
        signals = []

        data = record.get("data")

        collected = (
            record.get("collector_status") == "collected"
            and isinstance(data, dict)
        )

        if not collected:
            collector_outcomes["unavailable"] += 1
            signals.append("host_health_collector_unavailable")
            data = {}
        else:
            collector_outcomes["collected"] += 1

        hardware = data.get("hardware")

        if not isinstance(hardware, dict):
            hardware = {}

        temperature = hardware.get("temperature_c")

        if (
            type(temperature) not in (int, float)
            or not math.isfinite(temperature)
        ):
            temperature = None

        temperatures.append(temperature)

        if collected:
            if temperature is None:
                signals.append("temperature_unavailable")
            elif temperature >= temperature_warning:
                signals.append("temperature_elevated")

            if hardware.get("errors"):
                signals.append("hardware_read_error")

        throttle = hardware.get("throttle_flags")

        if not isinstance(throttle, dict):
            throttle = {}

        for name in flags:
            value = throttle.get(name)

            outcome = (
                str(value).lower()
                if type(value) is bool
                else "unknown"
            )

            flags[name][outcome] += 1

            if collected and name in CURRENT_FLAGS:
                if value is True:
                    signals.append(name)
                elif outcome == "unknown":
                    signals.append(f"{name}_unavailable")

        observations = data.get("services")

        if not isinstance(observations, dict):
            observations = {}

        for name, expected in EXPECTED_STATES.items():
            service = observations.get(name)

            if not collected:
                outcome = "collector_unavailable"

            elif (
                not isinstance(service, dict)
                or service.get("error") is not None
                or service.get("load_state") != "loaded"
                or service.get("active_state") not in (
                    "active", "inactive", "failed",
                    "activating", "deactivating",
                    "reloading", "maintenance", "refreshing",
                )
            ):
                outcome = "unavailable"
                signals.append(f"service_unavailable:{name}")

            elif service["active_state"] == expected:
                outcome = "expected"

            else:
                outcome = "unexpected"
                signals.append(f"service_unexpected:{name}")

            services[name][outcome] += 1

        if signals:
            affected += 1
            signal_counts.update(signals)

            if len(events) < max_events:
                events.append({
                    "snapshot_id": record.get("snapshot_id"),
                    "started_at_utc": record.get(
                        "started_at_utc"
                    ),
                    "signals": signals,
                    "temperature_c": temperature,
                    "hardware": hardware,
                    "services": observations,
                })

    return {
        "host_diagnostics_version": 1,
        "policy": "exploratory",
        "source_snapshots": total,
        "affected_snapshots": affected,
        "collector_outcomes": dict(collector_outcomes),
        "temperature_warning_c": temperature_warning,
        "temperature_c": describe_robust(temperatures),
        "signal_counts": dict(signal_counts),
        "services": {
            name: {
                "expected_state": EXPECTED_STATES[name],
                "outcomes": dict(counts),
            }
            for name, counts in services.items()
        },
        "current_throttle_flags": {
            name: dict(flags[name])
            for name in CURRENT_FLAGS
        },
        "historical_throttle_flags": {
            name: dict(flags[name])
            for name in HISTORICAL_FLAGS
        },
        "events_displayed": len(events),
        "events": events,
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--max-events", type=int, default=10)

    args = parser.parse_args()

    history = query_history(
        "host_health",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete host health history")

    report = analyze_host_health(
        history["records"],
        max_events=args.max_events,
    )

    report.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
