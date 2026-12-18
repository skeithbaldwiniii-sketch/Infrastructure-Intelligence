"""Validated host-specific runtime configuration."""

import ipaddress
import json
import os
import re

from pathlib import Path


DEFAULT_SERVICE_POLICY = {
    "systemd-journald.service": "active",
}


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate configuration key: {key}")

        result[key] = value

    return result


def load_service_policy():
    raw = os.environ.get("INFRA_SERVICE_POLICY")

    if raw is None:
        return DEFAULT_SERVICE_POLICY.copy()

    policy = json.loads(
        raw,
        object_pairs_hook=unique_object,
    )

    if not isinstance(policy, dict) or not policy:
        raise ValueError("Service policy must be a nonempty object")

    for service, expected in policy.items():
        if not re.fullmatch(
            r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*\.service",
            service,
        ):
            raise ValueError(f"Invalid service name: {service}")

        if expected not in ("active", "inactive"):
            raise ValueError(f"Invalid expected state: {expected}")

    return policy


def validate_address(value, version=None):
    if not isinstance(value, str):
        raise ValueError("IP address must be a string")

    address = ipaddress.ip_address(value)

    if version is not None and address.version != version:
        raise ValueError(f"Expected IPv{version} address")

    return str(address)


def address_override(name, version=None):
    if name not in os.environ:
        return None

    return validate_address(os.environ[name], version)


def local_dns_server(path=Path("/etc/resolv.conf")):
    override = address_override("INFRA_LOCAL_DNS")

    if override is not None:
        return override

    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeError):
        return None

    for line in lines:
        parts = line.split()

        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                return validate_address(parts[1])
            except ValueError:
                continue

    return None


SERVICE_POLICY = load_service_policy()
