"""Regression tests for independent host health diagnostics."""

import pytest

from analytics.availability import EXPECTED_STATES
from analytics.host_diagnostics import (
    CURRENT_FLAGS,
    HISTORICAL_FLAGS,
    analyze_host_health,
)


def make_record():
    return {
        "collector_status": "collected",
        "data": {
            "hardware": {
                "temperature_c": 40,
                "errors": {},
                "throttle_flags": {
                    name: False
                    for name in (
                        CURRENT_FLAGS + HISTORICAL_FLAGS
                    )
                },
            },
            "services": {
                name: {
                    "load_state": "loaded",
                    "active_state": expected,
                    "error": None,
                }
                for name, expected in EXPECTED_STATES.items()
            },
        },
    }


def test_host_healthy():
    result = analyze_host_health([make_record()])

    assert result["source_snapshots"] == 1
    assert result["affected_snapshots"] == 0
    assert result["temperature_c"]["median"] == 40

    for service in result["services"].values():
        assert service["outcomes"]["expected"] == 1


def test_host_temperature_warning():
    record = make_record()
    record["data"]["hardware"]["temperature_c"] = 70

    result = analyze_host_health([record])

    assert result["affected_snapshots"] == 1
    assert result["signal_counts"]["temperature_elevated"] == 1


def test_host_current_throttling():
    record = make_record()

    record["data"]["hardware"]["throttle_flags"][
        "undervoltage_now"
    ] = True

    result = analyze_host_health([record])

    assert result["affected_snapshots"] == 1
    assert result["signal_counts"]["undervoltage_now"] == 1


def test_host_historical_flag_not_current_incident():
    record = make_record()

    record["data"]["hardware"]["throttle_flags"][
        "undervoltage_occurred"
    ] = True

    result = analyze_host_health([record])

    assert result["affected_snapshots"] == 0

    assert result["historical_throttle_flags"][
        "undervoltage_occurred"
    ]["true"] == 1


def test_host_unexpected_service_state():
    record = make_record()

    record["data"]["services"][
        "example-app.service"
    ]["active_state"] = "failed"

    result = analyze_host_health([record])

    assert result["affected_snapshots"] == 1

    assert result["services"][
        "example-app.service"
    ]["outcomes"]["unexpected"] == 1


def test_host_expected_inactive_desktop():
    result = analyze_host_health([make_record()])

    assert result["services"][
        "lightdm.service"
    ]["expected_state"] == "inactive"

    assert result["services"][
        "lightdm.service"
    ]["outcomes"]["expected"] == 1


def test_host_unavailable_measurements():
    record = make_record()

    record["data"]["hardware"]["temperature_c"] = None

    del record["data"]["services"]["example-dns.service"]

    result = analyze_host_health([record])

    assert result["temperature_c"]["missing"] == 1
    assert result["affected_snapshots"] == 1

    assert result["signal_counts"][
        "service_unavailable:example-dns.service"
    ] == 1


def test_host_failed_collector():
    result = analyze_host_health([{
        "collector_status": "failed",
        "data": None,
    }])

    assert result["affected_snapshots"] == 1
    assert result["temperature_c"]["count"] == 0

    assert result["signal_counts"] == {
        "host_health_collector_unavailable": 1,
    }


def test_host_event_limit():
    records = [make_record() for _ in range(5)]

    for record in records:
        record["data"]["hardware"]["temperature_c"] = 75

    result = analyze_host_health(records, max_events=2)

    assert result["affected_snapshots"] == 5
    assert result["events_displayed"] == 2


def test_host_empty_history():
    result = analyze_host_health([])

    assert result["source_snapshots"] == 0
    assert result["affected_snapshots"] == 0
    assert result["temperature_c"]["median"] is None


def test_host_invalid_threshold():
    with pytest.raises(ValueError):
        analyze_host_health([], temperature_warning=-1)
