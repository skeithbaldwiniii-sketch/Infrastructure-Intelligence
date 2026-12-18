"""Regression tests for hardware and service monitoring."""

import subprocess

from collectors import host_health


def test_healthy_hardware(monkeypatch):
    outputs = {
        "measure_temp": "temp=41.3'C",
        "get_throttled": "throttled=0x0",
    }

    monkeypatch.setattr(
        host_health,
        "run_command",
        lambda args: outputs[args[-1]],
    )

    result = host_health.collect_hardware_metrics()

    assert result["temperature_c"] == 41.3
    assert result["throttle_raw"] == "0x0"
    assert not any(result["throttle_flags"].values())
    assert result["errors"] == {}


def test_decode_current_and_historical_flags():
    flags = host_health.decode_throttle_flags(0x50005)

    assert flags["undervoltage_now"] is True
    assert flags["throttled_now"] is True
    assert flags["undervoltage_occurred"] is True
    assert flags["throttling_occurred"] is True
    assert flags["frequency_capped_now"] is False


def test_temperature_failure_preserves_throttle_data(monkeypatch):
    def fake_command(args):
        if args[-1] == "measure_temp":
            raise FileNotFoundError("Temperature unavailable")

        return "throttled=0x0"

    monkeypatch.setattr(
        host_health,
        "run_command",
        fake_command,
    )

    result = host_health.collect_hardware_metrics()

    assert result["temperature_c"] is None
    assert result["throttle_raw"] == "0x0"
    assert "temperature" in result["errors"]


def test_malformed_throttle_output(monkeypatch):
    outputs = {
        "measure_temp": "temp=42.0'C",
        "get_throttled": "unexpected output",
    }

    monkeypatch.setattr(
        host_health,
        "run_command",
        lambda args: outputs[args[-1]],
    )

    result = host_health.collect_hardware_metrics()

    assert result["temperature_c"] == 42.0
    assert result["throttle_raw"] is None
    assert result["throttle_flags"] is None
    assert "throttling" in result["errors"]


def test_service_states(monkeypatch):
    for active, sub in (
        ("active", "running"),
        ("inactive", "dead"),
        ("failed", "failed"),
    ):
        output = (
            "LoadState=loaded\n"
            f"ActiveState={active}\n"
            f"SubState={sub}"
        )

        monkeypatch.setattr(
            host_health,
            "run_command",
            lambda args: output,
        )

        result = host_health.collect_service_status(
            "test.service"
        )

        assert result["load_state"] == "loaded"
        assert result["active_state"] == active
        assert result["sub_state"] == sub
        assert result["error"] is None


def test_incomplete_service_response(monkeypatch):
    monkeypatch.setattr(
        host_health,
        "run_command",
        lambda args: "LoadState=loaded",
    )

    result = host_health.collect_service_status(
        "test.service"
    )

    assert result["active_state"] is None
    assert result["error"] is not None


def test_service_timeout(monkeypatch):
    def timeout(args):
        raise subprocess.TimeoutExpired(args, 5)

    monkeypatch.setattr(
        host_health,
        "run_command",
        timeout,
    )

    result = host_health.collect_service_status(
        "test.service"
    )

    assert result["active_state"] is None
    assert result["error"] is not None


def test_complete_health_snapshot(monkeypatch):
    def fake_command(args):
        if args[-1] == "measure_temp":
            return "temp=41.3'C"

        if args[-1] == "get_throttled":
            return "throttled=0x0"

        return (
            "LoadState=loaded\n"
            "ActiveState=active\n"
            "SubState=running"
        )

    monkeypatch.setattr(
        host_health,
        "run_command",
        fake_command,
    )

    result = host_health.collect_host_health()

    assert result["schema_version"] == 1
    assert result["hostname"]
    assert result["timestamp_utc"].endswith("+00:00")
    assert result["hardware"]["temperature_c"] == 41.3
    assert set(result["services"]) == set(host_health.SERVICES)
