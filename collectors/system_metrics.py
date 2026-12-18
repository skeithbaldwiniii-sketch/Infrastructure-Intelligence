"""Collect system resource telemetry without modifying the host."""

import json
import socket
import time
from datetime import datetime, timezone

import psutil


def collect_system_metrics() -> dict:
    """Return a timestamped snapshot of host resource utilization."""

    cpu_percent = psutil.cpu_percent(interval=1.0)
    memory = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disk = psutil.disk_usage("/")

    return {
        "schema_version": 1,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "hostname": socket.gethostname(),

        # CPU
        "cpu_percent": cpu_percent,
        "cpu_logical_cores": psutil.cpu_count(logical=True),

        # Memory
        "memory_total_bytes": memory.total,
        "memory_available_bytes": memory.available,
        "memory_used_bytes": memory.total - memory.available,
        "memory_percent": memory.percent,

        # Swap
        "swap_total_bytes": swap.total,
        "swap_used_bytes": swap.used,
        "swap_percent": swap.percent,

        # Storage
        "disk_mountpoint": "/",
        "disk_total_bytes": disk.total,
        "disk_used_bytes": disk.used,
        "disk_free_bytes": disk.free,
        "disk_percent": disk.percent,

        # System uptime
        "uptime_seconds": max(
            0, int(time.time() - psutil.boot_time())
        ),
    }


def main() -> None:
    metrics = collect_system_metrics()
    print(json.dumps(metrics, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
