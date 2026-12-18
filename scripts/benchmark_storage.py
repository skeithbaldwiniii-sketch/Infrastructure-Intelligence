"""Benchmark telemetry storage using disposable databases."""

import copy
import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import tempfile
import time

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from database.storage import DEFAULT_DB, open_database
from database.migration import migrate_candidate
from database.inspection import inspect_database
from database.snapshot_storage import (
    read_snapshot,
    store_snapshot,
)

RUNS = 1440
INTERVAL_SECONDS = 60
MIN_FREE_BYTES = 4 * 1024**3
MAX_TEST_BYTES = 64 * 1024**2

TEMPLATE_DB = (
    DEFAULT_DB.parent
    / "migration_rehearsal_dpyeg1gi"
    / "candidate.sqlite3"
)


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_templates():
    with closing(
        open_database(TEMPLATE_DB, read_only=True)
    ) as connection:
        identifiers = connection.execute(
            """
            SELECT snapshot_id
            FROM collection_runs
            WHERE status = 'complete'
            ORDER BY started_at_utc
            LIMIT 5
            """
        ).fetchall()

    if len(identifiers) != 5:
        raise RuntimeError("Expected five template snapshots")

    return [
        read_snapshot(row[0], TEMPLATE_DB)
        for row in identifiers
    ]


def synthetic_snapshot(template, target_start):
    result = copy.deepcopy(template)

    original_start = datetime.fromisoformat(
        result["started_at_utc"]
    )

    offset = target_start - original_start

    def shifted(value):
        return (
            datetime.fromisoformat(value) + offset
        ).isoformat(timespec="microseconds")

    result["snapshot_id"] = str(uuid4())

    for field in ("started_at_utc", "completed_at_utc"):
        result[field] = shifted(result[field])

    for collector in result["collectors"].values():
        if collector["data"] is not None:
            data = collector["data"]
            data["timestamp_utc"] = shifted(
                data["timestamp_utc"]
            )

            if "boot_time_epoch" in data:
                data["boot_time_epoch"] += int(
                    offset.total_seconds()
                )

    return result


def check_capacity(directory):
    free = shutil.disk_usage(directory).free

    if free < MIN_FREE_BYTES:
        raise RuntimeError("Insufficient free disk space")

    allocated = sum(
        path.stat().st_size
        for path in directory.iterdir()
        if path.is_file()
    )

    if allocated > MAX_TEST_BYTES:
        raise RuntimeError("Benchmark size limit exceeded")


def main():
    os.umask(0o077)

    original_hash = checksum(DEFAULT_DB)
    template_hash = checksum(TEMPLATE_DB)

    templates = load_templates()

    origin = datetime.fromisoformat(
        templates[0]["started_at_utc"]
    )

    with tempfile.TemporaryDirectory(
        prefix="storage_benchmark_",
        dir=DEFAULT_DB.parent,
    ) as temporary:

        directory = Path(temporary)
        candidate = directory / "benchmark.sqlite3"

        check_capacity(directory)

        with closing(
            open_database(DEFAULT_DB, read_only=True)
        ) as source:
            with closing(
                sqlite3.connect(candidate)
            ) as destination:
                source.backup(destination)

        migrate_candidate(candidate)

        initial_size = candidate.stat().st_size
        latencies = []

        started = time.perf_counter()

        for index in range(RUNS):
            template = templates[index % len(templates)]

            target = origin + timedelta(
                seconds=index * INTERVAL_SECONDS
            )

            snapshot = synthetic_snapshot(
                template, target
            )

            write_started = time.perf_counter()

            store_snapshot(snapshot, candidate)

            latencies.append(
                time.perf_counter() - write_started
            )

            if (index + 1) % 120 == 0:
                check_capacity(directory)

                print(
                    f"Snapshots: {index + 1}/{RUNS} | "
                    f"Size: "
                    f"{candidate.stat().st_size / 1024**2:.2f} MiB",
                    flush=True,
                )

        elapsed = time.perf_counter() - started

        report = inspect_database(candidate)

        if (
            report["collection_runs"] != RUNS
            or report["collector_results"] != RUNS * 3
            or report["legacy_observations"] != 5
        ):
            raise RuntimeError("Unexpected database counts")

        final_size = candidate.stat().st_size
        growth = final_size - initial_size

        bytes_per_snapshot = growth / RUNS

        report.update({
            "mode": "DISPOSABLE_BENCHMARK",
            "simulated_hours": 24,
            "initial_size_bytes": initial_size,
            "final_size_bytes": final_size,
            "growth_bytes": growth,
            "bytes_per_snapshot": round(
                bytes_per_snapshot, 2
            ),
            "elapsed_seconds": round(elapsed, 3),
            "mean_write_ms": round(
                statistics.mean(latencies) * 1000, 3
            ),
            "median_write_ms": round(
                statistics.median(latencies) * 1000, 3
            ),
            "p95_write_ms": round(
                statistics.quantiles(
                    latencies,
                    n=100,
                    method="inclusive",
                )[94] * 1000,
                3,
            ),
            "max_write_ms": round(
                max(latencies) * 1000, 3
            ),
            "projected_storage": {},
        })

        for interval in (60, 120, 300):
            report["projected_storage"][
                f"interval_{interval}_seconds"
            ] = {
                f"{days}_days_mib": round(
                    bytes_per_snapshot
                    * days * 86400
                    / interval / 1024**2,
                    2,
                )
                for days in (30, 90, 365)
            }

    if checksum(DEFAULT_DB) != original_hash:
        raise RuntimeError("Original database changed")

    if checksum(TEMPLATE_DB) != template_hash:
        raise RuntimeError("Template database changed")

    report["original_database_unchanged"] = True
    report["template_database_unchanged"] = True
    report["benchmark_removed"] = not directory.exists()

    print("\n===== BENCHMARK RESULTS =====")

    print(json.dumps(report, indent=4))


if __name__ == "__main__":
    main()
