"""Collect network connectivity and interface telemetry."""

import json
import os
import re
import socket
import subprocess
import time

from datetime import datetime, timezone

import psutil


from runtime_config import (
    address_override,
    local_dns_server,
    validate_address,
)
EXTERNAL_DNS = "1.1.1.1"
EXTERNAL_IPV4 = "1.1.1.1"
EXTERNAL_IPV6 = "2606:4700:4700::1111"
DNS_TEST_DOMAIN = "example.com"


def run_command(args, timeout=10):
    """Run a bounded, read-only diagnostic command."""

    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "LC_ALL": "C"},
        check=False,
    )


def discover_gateway():
    """Discover the IPv4 gateway for the external probe route."""

    override = address_override("INFRA_GATEWAY", version=4)

    if override is not None:
        return override

    try:
        command = run_command([
            "ip", "-j", "-4", "route", "get", EXTERNAL_IPV4,
        ], timeout=3)

        if command.returncode != 0:
            return None

        routes = json.loads(command.stdout)

        if (
            not isinstance(routes, list)
            or len(routes) != 1
            or not isinstance(routes[0], dict)
        ):
            return None

        return validate_address(
            routes[0].get("gateway"), version=4
        )

    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def probe_ping(target):
    """Measure IPv4 packet loss and latency."""

    result = {
        "target": target,
        "status": "unknown",
        "packets_sent": None,
        "packets_received": None,
        "packet_loss_percent": None,
        "latency_avg_ms": None,
        "error": None,
    }

    if target is None:
        result["error"] = "IPv4 gateway unavailable"
        return result

    try:
        command = run_command([
            "ping", "-4", "-n",
            "-c", "3",
            "-W", "2",
            "-w", "8",
            target,
        ])

        output = command.stdout

        packets = re.search(
            r"(\d+) packets transmitted,\s+"
            r"(\d+) (?:packets )?received",
            output,
        )

        latency = re.search(
            r"=\s*[\d.]+/([\d.]+)/[\d.]+/[\d.]+",
            output,
        )

        if command.returncode not in (0, 1) or not packets:
            raise ValueError(
                command.stderr.strip()
                or "Unrecognized ping response"
            )

        sent = int(packets.group(1))
        received = int(packets.group(2))

        if sent <= 0 or not 0 <= received <= sent:
            raise ValueError("Invalid packet counts")

        result["packets_sent"] = sent
        result["packets_received"] = received
        result["packet_loss_percent"] = (
            (sent - received) / sent * 100
        )

        result["status"] = "ok" if received else "failed"

        if latency:
            result["latency_avg_ms"] = float(
                latency.group(1)
            )

    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
    ) as exc:
        result["error"] = str(exc)

    return result


def probe_tcp(target, family, port=443, timeout=3):
    """Test external TCP connectivity without DNS resolution."""

    result = {
        "target": target,
        "port": port,
        "status": "unknown",
        "latency_ms": None,
        "error": None,
    }

    started = time.perf_counter()

    try:
        with socket.socket(
            family, socket.SOCK_STREAM
        ) as connection:
            connection.settimeout(timeout)
            connection.connect((target, port))

        result["status"] = "ok"
        result["latency_ms"] = round(
            (time.perf_counter() - started) * 1000,
            3,
        )

    except OSError as exc:
        result["status"] = "failed"
        result["error"] = str(exc)

    return result


def probe_dns(server, domain=DNS_TEST_DOMAIN):
    """Measure DNS response status and latency."""

    result = {
        "server": server,
        "domain": domain,
        "status": "unknown",
        "response_code": None,
        "query_time_ms": None,
        "stale_answer": None,
        "error": None,
    }

    if server is None:
        result["error"] = "Local DNS resolver unavailable"
        return result

    try:
        command = run_command([
            "dig",
            f"@{server}",
            domain,
            "A",
            "+time=2",
            "+tries=1",
            "+noall",
            "+comments",
            "+answer",
            "+stats",
        ], timeout=5)

        output = command.stdout

        status = re.search(
            r"status:\s*([A-Z]+)",
            output,
        )

        latency = re.search(
            r"Query time:\s*(\d+)\s*msec",
            output,
        )

        answer = re.search(
            r"(?m)^[^;\s]\S*\s+\d+\s+IN\s+A\s+\S+",
            output,
        )

        if status:
            result["response_code"] = status.group(1)

        if latency:
            result["query_time_ms"] = int(
                latency.group(1)
            )

        if not status:
            message = (
                output + "\n" + command.stderr
            ).strip()

            if "no servers could be reached" in message.lower():
                result["status"] = "failed"
            else:
                result["status"] = "unknown"

            result["error"] = message or "No DNS response"
            return result

        result["stale_answer"] = bool(
            re.search(r"EDE:\s*3\b", output)
        )

        if (
            command.returncode == 0
            and result["response_code"] == "NOERROR"
            and answer
        ):
            result["status"] = "ok"
        else:
            result["status"] = "failed"

    except (OSError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)

    return result


def collect_interface_metrics():
    """Return raw cumulative counters by network interface."""

    counters = psutil.net_io_counters(
        pernic=True,
        nowrap=False,
    )

    return {
        name: {
            "bytes_sent": values.bytes_sent,
            "bytes_received": values.bytes_recv,
            "packets_sent": values.packets_sent,
            "packets_received": values.packets_recv,
            "errors_in": values.errin,
            "errors_out": values.errout,
            "drops_in": values.dropin,
            "drops_out": values.dropout,
        }
        for name, values in counters.items()
    }


def collect_network_metrics():
    """Collect a timestamped network diagnostic snapshot."""

    started = time.perf_counter()

    result = {
        "schema_version": 1,
        "hostname": socket.gethostname(),
        "boot_time_epoch": int(psutil.boot_time()),
        "gateway": probe_ping(discover_gateway()),
        "external_ipv4": probe_tcp(
            EXTERNAL_IPV4, socket.AF_INET
        ),
        "external_ipv6": probe_tcp(
            EXTERNAL_IPV6, socket.AF_INET6
        ),
        "local_dns": probe_dns(local_dns_server()),
        "external_dns": probe_dns(EXTERNAL_DNS),
        "interfaces": collect_interface_metrics(),
    }

    result["timestamp_utc"] = datetime.now(
        timezone.utc
    ).isoformat()

    result["collection_duration_seconds"] = round(
        time.perf_counter() - started,
        3,
    )

    return result


def main():
    print(json.dumps(
        collect_network_metrics(),
        indent=4,
        allow_nan=False,
    ))


if __name__ == "__main__":
    main()
