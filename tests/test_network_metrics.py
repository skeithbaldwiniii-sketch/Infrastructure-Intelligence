"""Regression tests for network telemetry."""

import socket
import subprocess

from types import SimpleNamespace

from collectors import network_metrics as nm


def response(stdout="", stderr="", returncode=0):
    return SimpleNamespace(
        stdout=stdout,
        stderr=stderr,
        returncode=returncode,
    )


def test_gateway_success(monkeypatch):
    output = (
        "3 packets transmitted, 3 received, "
        "0% packet loss\n"
        "rtt min/avg/max/mdev = "
        "3.115/3.294/3.409/0.128 ms"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(output),
    )

    result = nm.probe_ping("192.0.2.1")

    assert result["status"] == "ok"
    assert result["packet_loss_percent"] == 0
    assert result["latency_avg_ms"] == 3.294
    assert result["packets_received"] == 3


def test_gateway_partial_packet_loss(monkeypatch):
    output = (
        "3 packets transmitted, 2 received, "
        "33% packet loss"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(
            output, returncode=1
        ),
    )

    result = nm.probe_ping("192.0.2.1")

    assert result["status"] == "ok"
    assert 33 < result["packet_loss_percent"] < 34


def test_gateway_unreachable(monkeypatch):
    output = (
        "3 packets transmitted, 0 received, "
        "100% packet loss"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(
            output, returncode=1
        ),
    )

    result = nm.probe_ping("192.0.2.1")

    assert result["status"] == "failed"
    assert result["packet_loss_percent"] == 100
    assert result["latency_avg_ms"] is None


def test_missing_ping_command(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("ping unavailable")

    monkeypatch.setattr(nm, "run_command", missing)

    result = nm.probe_ping("192.0.2.1")

    assert result["status"] == "unknown"
    assert result["error"] is not None


def test_successful_dns_query(monkeypatch):
    output = (
        ";; status: NOERROR, id: 1234\n"
        "example.com. 60 IN A 104.20.23.154\n"
        ";; Query time: 31 msec\n"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(output),
    )

    result = nm.probe_dns("127.0.0.1")

    assert result["status"] == "ok"
    assert result["response_code"] == "NOERROR"
    assert result["query_time_ms"] == 31
    assert result["stale_answer"] is False


def test_stale_dns_answer(monkeypatch):
    output = (
        ";; status: NOERROR, id: 1234\n"
        "; EDE: 3 (Stale Answer)\n"
        "example.com. 0 IN A 104.20.23.154\n"
        ";; Query time: 0 msec\n"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(output),
    )

    result = nm.probe_dns("127.0.0.1")

    assert result["status"] == "ok"
    assert result["stale_answer"] is True


def test_dns_servfail(monkeypatch):
    output = (
        ";; status: SERVFAIL, id: 1234\n"
        ";; Query time: 50 msec\n"
    )

    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(output),
    )

    result = nm.probe_dns("127.0.0.1")

    assert result["status"] == "failed"
    assert result["response_code"] == "SERVFAIL"


def test_dns_timeout(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("dig", 5)

    monkeypatch.setattr(nm, "run_command", timeout)

    result = nm.probe_dns("127.0.0.1")

    assert result["status"] == "unknown"
    assert result["error"] is not None


def test_dns_no_answer(monkeypatch):
    monkeypatch.setattr(
        nm, "run_command",
        lambda *args, **kwargs: response(
            ";; status: NOERROR, id: 1234"
        ),
    )

    result = nm.probe_dns("127.0.0.1")

    assert result["status"] == "failed"


def test_tcp_connection_failure(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("Network unreachable")

    monkeypatch.setattr(nm.socket, "socket", unavailable)

    result = nm.probe_tcp(
        "1.1.1.1", socket.AF_INET
    )

    assert result["status"] == "failed"
    assert result["latency_ms"] is None
    assert result["error"] is not None


def test_interface_counters(monkeypatch):
    counters = SimpleNamespace(
        bytes_sent=1000,
        bytes_recv=2000,
        packets_sent=10,
        packets_recv=20,
        errin=0,
        errout=0,
        dropin=1,
        dropout=0,
    )

    monkeypatch.setattr(
        nm.psutil,
        "net_io_counters",
        lambda **kwargs: {"wlan0": counters},
    )

    result = nm.collect_interface_metrics()

    assert result["wlan0"]["bytes_sent"] == 1000
    assert result["wlan0"]["bytes_received"] == 2000
    assert result["wlan0"]["drops_in"] == 1
