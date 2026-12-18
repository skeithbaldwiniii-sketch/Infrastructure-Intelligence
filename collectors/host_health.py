"""Collect Raspberry Pi hardware and system service health."""

import json
import re
import socket
import subprocess

from datetime import datetime, timezone


from runtime_config import SERVICE_POLICY

SERVICES = tuple(SERVICE_POLICY)


THROTTLE_BITS = {
    "undervoltage_now": 0,
    "frequency_capped_now": 1,
    "throttled_now": 2,
    "soft_temperature_limit_now": 3,
    "undervoltage_occurred": 16,
    "frequency_capping_occurred": 17,
    "throttling_occurred": 18,
    "soft_temperature_limit_occurred": 19,
}


def run_command(args):
    """Execute a read-only command with a bounded timeout."""

    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )

    return result.stdout.strip()


def decode_throttle_flags(value):
    """Decode documented Raspberry Pi throttle flags."""

    return {
        name: bool(value & (1 << bit))
        for name, bit in THROTTLE_BITS.items()
    }


def collect_hardware_metrics():
    """Collect temperature and power health independently."""

    result = {
        "temperature_c": None,
        "throttle_raw": None,
        "throttle_flags": None,
        "errors": {},
    }

    try:
        output = run_command(
            ["vcgencmd", "measure_temp"]
        )

        match = re.fullmatch(
            r"temp=(-?\d+(?:\.\d+)?)'C",
            output,
        )

        if not match:
            raise ValueError("Unexpected temperature output")

        result["temperature_c"] = float(match.group(1))

    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        result["errors"]["temperature"] = str(exc)

    try:
        output = run_command(
            ["vcgencmd", "get_throttled"]
        )

        match = re.fullmatch(
            r"throttled=(0x[0-9a-fA-F]+)",
            output,
        )

        if not match:
            raise ValueError("Unexpected throttle output")

        value = int(match.group(1), 16)

        result["throttle_raw"] = hex(value)
        result["throttle_flags"] = decode_throttle_flags(value)

    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        result["errors"]["throttling"] = str(exc)

    return result


def collect_service_status(service):
    """Read structured systemd service status."""

    result = {
        "load_state": None,
        "active_state": None,
        "sub_state": None,
        "error": None,
    }

    try:
        output = run_command([
            "systemctl",
            "show",
            "--no-pager",
            "-p", "LoadState",
            "-p", "ActiveState",
            "-p", "SubState",
            service,
        ])

        properties = {}

        for line in output.splitlines():
            key, separator, value = line.partition("=")

            if separator:
                properties[key] = value

        expected = (
            "LoadState",
            "ActiveState",
            "SubState",
        )

        if not all(properties.get(key) for key in expected):
            raise ValueError("Incomplete systemd response")

        result.update({
            "load_state": properties["LoadState"],
            "active_state": properties["ActiveState"],
            "sub_state": properties["SubState"],
        })

    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        result["error"] = str(exc)

    return result


def collect_service_health():
    """Collect status for all configured services."""

    return {
        service: collect_service_status(service)
        for service in SERVICES
    }


def collect_host_health():
    """Return a timestamped hardware and service snapshot."""

    hardware = collect_hardware_metrics()
    services = collect_service_health()

    return {
        "schema_version": 1,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),
        "hardware": hardware,
        "services": services,
    }


def main():
    print(json.dumps(
        collect_host_health(),
        indent=4,
        allow_nan=False,
    ))


if __name__ == "__main__":
    main()
