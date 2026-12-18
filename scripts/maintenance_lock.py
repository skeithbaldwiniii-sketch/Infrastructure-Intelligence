"""Exclusive lock for backup maintenance operations."""

import fcntl
import os
import stat

from contextlib import contextmanager
from pathlib import Path


@contextmanager
def maintenance_lock(backup_root):
    root = Path(backup_root)

    root.mkdir(mode=0o700, exist_ok=True)

    if (
        root.is_symlink()
        or not root.is_dir()
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise RuntimeError("Unsafe maintenance directory")

    path = root / ".maintenance.lock"

    fd = os.open(
        path,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )

    try:
        metadata = os.fstat(fd)

        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_nlink != 1
            or metadata.st_mode & 0o077
        ):
            raise RuntimeError("Unsafe maintenance lock")

        try:
            fcntl.flock(
                fd, fcntl.LOCK_EX | fcntl.LOCK_NB
            )
        except BlockingIOError as exc:
            raise RuntimeError(
                "Another maintenance operation is running"
            ) from exc

        yield

    finally:
        os.close(fd)
