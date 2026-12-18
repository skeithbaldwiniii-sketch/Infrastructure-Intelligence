"""Runtime configuration and unavailable measurement safeguards."""

import json

from types import SimpleNamespace

import pytest

import runtime_config as config

from collectors import network_metrics as network
from collectors.host_health import SERVICES
from analytics.availability import EXPECTED_STATES
from database.diagnostic_validation import (
    validate_gateway,
    validate_dns,
)


def test_default_service_policy(monkeypatch):
    monkeypatch.delenv("INFRA_SERVICE_POLICY", raising=False)

    assert config.load_service_policy() == {
        "systemd-journald.service": "active",
    }


def test_custom_service_policy(monkeypatch):
    policy = {
        "example.service": "active",
        "desktop.service": "inactive",
    }

    monkeypatch.setenv(
        "INFRA_SERVICE_POLICY",
        json.dumps(policy),
    )

    assert config.load_service_policy() == policy


def test_shared_service_policy():
    assert set(SERVICES) == set(EXPECTED_STATES)


@pytest.mark.parametrize("policy", [
    "{}",
    "[]",
    '{"example.service":"failed"}',
    '{"--help":"active"}',
    '{"example.timer":"active"}',
    '{"example.service":"active","example.service":"inactive"}',
])
def test_invalid_service_policy(monkeypatch, policy):
    monkeypatch.setenv("INFRA_SERVICE_POLICY", policy)

    with pytest.raises(ValueError):
        config.load_service_policy()


def test_gateway_override(monkeypatch):
    monkeypatch.setenv("INFRA_GATEWAY", "192.0.2.1")

    assert network.discover_gateway() == "192.0.2.1"


@pytest.mark.parametrize("value", ["invalid", "::1", ""])
def test_invalid_gateway_override(monkeypatch, value):
    monkeypatch.setenv("INFRA_GATEWAY", value)

    with pytest.raises(ValueError):
        network.discover_gateway()


def test_gateway_discovery(monkeypatch):
    monkeypatch.delenv("INFRA_GATEWAY", raising=False)

    monkeypatch.setattr(
        network,
        "run_command",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout='[{"gateway":"192.0.2.1"}]',
        ),
    )

    assert network.discover_gateway() == "192.0.2.1"


@pytest.mark.parametrize("output", [
    "[]",
    "not json",
    '[{"dev":"eth0"}]',
    '[{"gateway":"::1"}]',
])
def test_gateway_unavailable(monkeypatch, output):
    monkeypatch.delenv("INFRA_GATEWAY", raising=False)

    monkeypatch.setattr(
        network,
        "run_command",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=output,
        ),
    )

    assert network.discover_gateway() is None


def test_dns_discovery(tmp_path, monkeypatch):
    monkeypatch.delenv("INFRA_LOCAL_DNS", raising=False)

    path = tmp_path / "resolv.conf"

    path.write_text(
        "# Test resolver\n"
        "nameserver invalid\n"
        "nameserver 192.0.2.53\n"
    )

    assert config.local_dns_server(path) == "192.0.2.53"


def test_dns_override(tmp_path, monkeypatch):
    monkeypatch.setenv("INFRA_LOCAL_DNS", "127.0.0.1")

    assert config.local_dns_server(tmp_path / "missing") == "127.0.0.1"


def test_dns_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("INFRA_LOCAL_DNS", raising=False)

    assert config.local_dns_server(tmp_path / "missing") is None


def test_missing_gateway_measurement(monkeypatch):
    monkeypatch.setattr(
        network,
        "run_command",
        lambda *args, **kwargs: pytest.fail("Unexpected probe"),
    )

    result = network.probe_ping(None)

    assert result["target"] is None
    assert result["status"] == "unknown"

    validate_gateway(result)


def test_missing_dns_measurement(monkeypatch):
    monkeypatch.setattr(
        network,
        "run_command",
        lambda *args, **kwargs: pytest.fail("Unexpected probe"),
    )

    result = network.probe_dns(None)

    assert result["server"] is None
    assert result["status"] == "unknown"

    validate_dns(result)


def test_missing_gateway_cannot_report_success():
    result = network.probe_ping(None)
    result["status"] = "ok"
    result["error"] = None

    with pytest.raises(ValueError):
        validate_gateway(result)


def test_missing_dns_cannot_report_failure():
    result = network.probe_dns(None)
    result["status"] = "failed"

    with pytest.raises(ValueError):
        validate_dns(result)
