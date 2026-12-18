"""Validate hardware, service and network diagnostics."""

import ipaddress
import math
import re

from collectors.host_health import decode_throttle_flags
from database.measurement_validation import require


def fields(data, expected, label):
    require(
        isinstance(data, dict) and set(data) == set(expected),
        f"Invalid fields: {label}",
    )


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return (
        type(value) in (int, float)
        and math.isfinite(value)
    )


def nonnegative(value):
    return number(value) and value >= 0


def counter(value):
    return type(value) is int and value >= 0


def valid_ip(value, version=None):
    if not isinstance(value, str):
        return False

    try:
        address = ipaddress.ip_address(value)
        return version is None or address.version == version
    except ValueError:
        return False


def validate_hardware(data):
    fields(data, (
        "temperature_c",
        "throttle_raw",
        "throttle_flags",
        "errors",
    ), "hardware")

    errors = data["errors"]

    require(
        isinstance(errors, dict)
        and set(errors).issubset({
            "temperature", "throttling"
        })
        and all(isinstance(v, str) for v in errors.values()),
        "Invalid hardware errors",
    )

    temperature = data["temperature_c"]

    if temperature is None:
        require(
            "temperature" in errors,
            "Missing temperature without error",
        )
    else:
        require(
            number(temperature)
            and temperature >= -273.15
            and "temperature" not in errors,
            "Invalid temperature measurement",
        )

    raw = data["throttle_raw"]
    flags = data["throttle_flags"]

    if raw is None:
        require(
            flags is None and "throttling" in errors,
            "Missing throttle data without error",
        )
    else:
        require(
            isinstance(raw, str)
            and re.fullmatch(r"0x[0-9a-fA-F]+", raw)
            and "throttling" not in errors,
            "Invalid throttle register",
        )

        expected = decode_throttle_flags(int(raw, 16))

        require(
            isinstance(flags, dict)
            and all(type(v) is bool for v in flags.values())
            and flags == expected,
            "Throttle flags disagree with register",
        )


def validate_services(services):
    require(
        isinstance(services, dict) and bool(services),
        "Invalid service collection",
    )

    for name, result in services.items():
        require(nonempty(name), "Invalid service name")

        states = (
            "load_state",
            "active_state",
            "sub_state",
        )

        fields(result, (*states, "error"), name)

        if result["error"] is None:
            require(
                all(nonempty(result[k]) for k in states),
                f"Incomplete service state: {name}",
            )
        else:
            require(
                isinstance(result["error"], str)
                and all(result[k] is None for k in states),
                f"Inconsistent service error: {name}",
            )


def validate_host_health(data):
    fields(data, (
        "schema_version",
        "timestamp_utc",
        "hostname",
        "hardware",
        "services",
    ), "host health")

    validate_hardware(data["hardware"])
    validate_services(data["services"])


def validate_probe_status(data):
    require(
        data["status"] in ("ok", "failed", "unknown"),
        "Invalid probe status",
    )

    require(
        data["error"] is None
        or isinstance(data["error"], str),
        "Invalid probe error",
    )

    if data["status"] == "ok":
        require(
            data["error"] is None,
            "Successful probe contains an error",
        )


def validate_gateway(data):
    fields(data, (
        "target",
        "status",
        "packets_sent",
        "packets_received",
        "packet_loss_percent",
        "latency_avg_ms",
        "error",
    ), "gateway")

    validate_probe_status(data)

    require(
        (
            data["target"] is None
            and data["status"] == "unknown"
        )
        or valid_ip(data["target"], 4),
        "Invalid gateway address",
    )

    sent = data["packets_sent"]
    received = data["packets_received"]
    loss = data["packet_loss_percent"]
    latency = data["latency_avg_ms"]

    if data["status"] == "unknown":
        require(
            all(v is None for v in (
                sent, received, loss, latency
            ))
            and isinstance(data["error"], str),
            "Invalid unknown gateway result",
        )
        return

    require(
        counter(sent) and sent > 0
        and counter(received) and received <= sent,
        "Invalid gateway packet counts",
    )

    require(
        number(loss)
        and 0 <= loss <= 100
        and math.isclose(
            loss,
            (sent - received) / sent * 100,
            abs_tol=0.01,
        ),
        "Invalid gateway packet loss",
    )

    require(
        latency is None or nonnegative(latency),
        "Invalid gateway latency",
    )

    require(
        data["error"] is None
        and data["status"] == (
            "ok" if received else "failed"
        ),
        "Gateway status disagrees with packet counts",
    )

    if received == 0:
        require(
            latency is None,
            "Gateway latency without received packets",
        )


def validate_tcp(data, version):
    fields(data, (
        "target",
        "port",
        "status",
        "latency_ms",
        "error",
    ), f"IPv{version} TCP")

    validate_probe_status(data)

    require(
        valid_ip(data["target"], version),
        f"Invalid IPv{version} address",
    )

    require(
        type(data["port"]) is int
        and 1 <= data["port"] <= 65535,
        "Invalid TCP port",
    )

    if data["status"] == "ok":
        require(
            nonnegative(data["latency_ms"]),
            "Invalid TCP latency",
        )
    else:
        require(
            data["latency_ms"] is None
            and isinstance(data["error"], str),
            "Inconsistent TCP failure",
        )


def validate_dns(data):
    fields(data, (
        "server",
        "domain",
        "status",
        "response_code",
        "query_time_ms",
        "stale_answer",
        "error",
    ), "DNS probe")

    validate_probe_status(data)

    require(
        (
            (
                data["server"] is None
                and data["status"] == "unknown"
                and data["response_code"] is None
                and data["query_time_ms"] is None
                and data["stale_answer"] is None
            )
            or valid_ip(data["server"])
        )
        and nonempty(data["domain"]),
        "Invalid DNS target",
    )

    latency = data["query_time_ms"]
    code = data["response_code"]
    stale = data["stale_answer"]

    require(
        latency is None or counter(latency),
        "Invalid DNS latency",
    )

    if code is None:
        require(
            stale is None
            and data["status"] != "ok"
            and isinstance(data["error"], str),
            "Inconsistent missing DNS response",
        )
    else:
        require(
            isinstance(code, str)
            and re.fullmatch(r"[A-Z]+", code)
            and type(stale) is bool,
            "Invalid DNS response metadata",
        )

        require(
            data["status"] != "unknown",
            "Unknown DNS status with response",
        )

        if data["status"] == "ok":
            require(
                code == "NOERROR",
                "Successful DNS probe has error response",
            )


def validate_interfaces(interfaces):
    require(
        isinstance(interfaces, dict),
        "Invalid interface collection",
    )

    expected = (
        "bytes_sent",
        "bytes_received",
        "packets_sent",
        "packets_received",
        "errors_in",
        "errors_out",
        "drops_in",
        "drops_out",
    )

    for name, values in interfaces.items():
        require(nonempty(name), "Invalid interface name")
        fields(values, expected, name)

        require(
            all(counter(v) for v in values.values()),
            f"Invalid interface counter: {name}",
        )


def validate_network(data):
    fields(data, (
        "schema_version",
        "hostname",
        "timestamp_utc",
        "boot_time_epoch",
        "gateway",
        "external_ipv4",
        "external_ipv6",
        "local_dns",
        "external_dns",
        "interfaces",
        "collection_duration_seconds",
    ), "network")

    require(
        counter(data["boot_time_epoch"]),
        "Invalid boot timestamp",
    )

    require(
        nonnegative(data["collection_duration_seconds"]),
        "Invalid network collection duration",
    )

    validate_gateway(data["gateway"])
    validate_tcp(data["external_ipv4"], 4)
    validate_tcp(data["external_ipv6"], 6)
    validate_dns(data["local_dns"])
    validate_dns(data["external_dns"])
    validate_interfaces(data["interfaces"])
