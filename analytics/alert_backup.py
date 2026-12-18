"""Verified backup and restoration of persistent shadow alerts."""

import argparse
import hashlib
import json
import os
import sqlite3
import time

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from analytics.alert_store import (
    open_store,
    summarize_store,
    check_store_space,
    enforce_store_capacity,
)
from scripts.maintenance_lock import maintenance_lock


BACKUP_TIMEOUT_SECONDS = 30


def logical_digest(conn):
    digest = hashlib.sha256()

    for line in conn.iterdump():
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")

    return digest.hexdigest()


def verify_integrity(conn):
    result = conn.execute(
        "PRAGMA integrity_check"
    ).fetchall()

    if result != [("ok",)]:
        raise RuntimeError("Alert database integrity failure")


def inspect_copy(path):
    with open_store(path, read_only=True) as conn:
        conn.execute("BEGIN")

        verify_integrity(conn)

        return {
            "summary": summarize_store(conn),
            "logical_sha256": logical_digest(conn),
        }


def verified_copy(source, destination):
    source = Path(source).absolute()
    destination = Path(destination).absolute()

    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    check_store_space(destination)

    with maintenance_lock(source.parent):
        with TemporaryDirectory(
            prefix=".alert_copy_",
            dir=destination.parent,
        ) as directory:
            candidate = Path(directory) / "alerts.sqlite3"

            fd = os.open(
                candidate,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
            os.close(fd)

            with open_store(source, read_only=True) as src:
                src.execute("BEGIN")

                verify_integrity(src)

                expected = {
                    "summary": summarize_store(src),
                    "logical_sha256": logical_digest(src),
                }

                deadline = (
                    time.monotonic() + BACKUP_TIMEOUT_SECONDS
                )

                def progress(status, remaining, total):
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            "Alert database copy timed out"
                        )

                with closing(sqlite3.connect(candidate)) as dst:
                    src.backup(
                        dst,
                        pages=256,
                        progress=progress,
                        sleep=0.05,
                    )

                    enforce_store_capacity(dst)

            actual = inspect_copy(candidate)

            if actual != expected:
                raise RuntimeError("Alert database copy mismatch")

            with candidate.open("rb") as handle:
                physical_digest = hashlib.file_digest(
                    handle, "sha256"
                ).hexdigest()

                os.fsync(handle.fileno())

            size = candidate.stat().st_size

            # Atomic publication without replacing an existing file.
            os.link(candidate, destination)
            candidate.unlink()

            directory_fd = os.open(
                destination.parent,
                os.O_RDONLY | os.O_DIRECTORY,
            )

            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    return {
        "alert_backup_version": 1,
        "status": "verified",
        "source": str(source),
        "destination": str(destination),
        "size_bytes": size,
        "sha256": physical_digest,
        "logical_sha256": actual["logical_sha256"],
        "integrity": "ok",
        "summary": actual["summary"],
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--source", required=True)
    parser.add_argument("--destination", required=True)

    args = parser.parse_args()

    result = verified_copy(
        args.source,
        args.destination,
    )

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
