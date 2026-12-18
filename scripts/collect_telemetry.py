"""Execute one infrastructure telemetry collection."""

import argparse
import json

from contextlib import closing

from collectors.snapshot import collect_snapshot
from database.storage import DEFAULT_DB
from database.snapshot_storage import (
    open_candidate,
    validate_snapshot,
    store_snapshot,
)


def run_once(*, record=False):
    """Collect and validate one snapshot."""

    if record:
        with closing(open_candidate(
            DEFAULT_DB,
            read_only=True,
            allow_production=True,
        )):
            pass

    snapshot = collect_snapshot()
    validate_snapshot(snapshot)

    if record:
        store_snapshot(
            snapshot,
            DEFAULT_DB,
            allow_production=True,
        )

    return {
        "snapshot_id": snapshot["snapshot_id"],
        "status": snapshot["status"],
        "collection_summary": snapshot["collection_summary"],
        "duration_seconds": snapshot["duration_seconds"],
        "stored": record,
    }


def main(argv=None):
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--record",
        action="store_true",
        help="Authorize production snapshot persistence",
    )

    args = parser.parse_args(argv)

    report = run_once(record=args.record)

    print(json.dumps(report, allow_nan=False))

    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
