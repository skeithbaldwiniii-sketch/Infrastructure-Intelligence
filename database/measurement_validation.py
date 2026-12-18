"""Field-level validation of infrastructure measurements."""

from database.storage import validate_metrics


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_system_measurements(data):
    """Validate system telemetry before V2 persistence."""

    # Reuse the established V1 field and type validation.
    validate_metrics(data)

    # Enforce relationships previously protected by V1 SQL.
    require(
        data["cpu_logical_cores"] > 0,
        "CPU core count must be positive",
    )

    require(
        data["memory_used_bytes"]
        + data["memory_available_bytes"]
        == data["memory_total_bytes"],
        "Inconsistent memory measurements",
    )

    require(
        data["swap_used_bytes"]
        <= data["swap_total_bytes"],
        "Swap usage exceeds capacity",
    )

    require(
        data["disk_used_bytes"]
        + data["disk_free_bytes"]
        <= data["disk_total_bytes"],
        "Disk measurements exceed capacity",
    )
