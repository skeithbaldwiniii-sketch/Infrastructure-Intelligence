"""Regression tests for hardware and service aggregation."""

from analytics.hardware_aggregation import (
    THROTTLE_FLAGS,
    summarize_hardware,
)


def hardware_row(
    temperature=40.0,
    flags=None,
    errors=None,
):
    return {
        "collector_status": "collected",
        "data": {
            "hardware": {
                "temperature_c": temperature,
                "throttle_flags": (
                    dict.fromkeys(THROTTLE_FLAGS, False)
                    if flags is None else flags
                ),
                "errors": errors or {},
            },
            "services": {
                "ssh.service": {
                    "active_state": "active",
                    "load_state": "loaded",
                    "error": None,
                },
                "lightdm.service": {
                    "active_state": "inactive",
                    "load_state": "loaded",
                    "error": None,
                },
            },
        },
    }


def test_hardware_temperature_statistics():
    report = summarize_hardware([
        hardware_row(40),
        hardware_row(42),
        hardware_row(44),
    ])

    temperature = report["temperature_c"]

    assert temperature["count"] == 3
    assert temperature["mean"] == 42
    assert temperature["minimum"] == 40
    assert temperature["maximum"] == 44


def test_hardware_missing_observations():
    report = summarize_hardware([
        hardware_row(
            temperature=None,
            flags={},
            errors={"temperature": "Unavailable"},
        ),
        {
            "collector_status": "failed",
            "data": None,
        },
    ])

    assert report["snapshots"] == 2
    assert report["host_health_collector_failures"] == 1
    assert report["temperature_c"]["missing"] == 2
    assert report["temperature_c"]["mean"] is None
    assert report["hardware_errors"]["temperature"] == 1

    assert all(
        counts["unknown"] == 2
        for counts in report[
            "throttle_flag_observations"
        ].values()
    )


def test_historical_flags_are_distinct():
    flags = dict.fromkeys(THROTTLE_FLAGS, False)
    flags["undervoltage_occurred"] = True

    report = summarize_hardware([
        hardware_row(flags=flags),
        hardware_row(flags=flags),
    ])

    observed = report["throttle_flag_observations"]

    assert observed["undervoltage_occurred"]["true"] == 2
    assert observed["undervoltage_now"]["true"] == 0
    assert observed["undervoltage_now"]["false"] == 2


def test_hardware_service_expectations():
    report = summarize_hardware([hardware_row()])

    services = report["services"]

    assert services["ssh.service"][
        "expected_state_rate_percent"
    ] == 100

    assert services["lightdm.service"][
        "expected_state_rate_percent"
    ] == 100

    assert services["example-dns.service"][
        "outcomes"
    ]["service_missing"] == 1


def test_empty_hardware_bucket():
    report = summarize_hardware([])

    assert report["snapshots"] == 0
    assert report["temperature_c"]["count"] == 0
    assert report["temperature_c"]["mean"] is None

    assert report["services"]["ssh.service"][
        "expected_state_rate_percent"
    ] is None
