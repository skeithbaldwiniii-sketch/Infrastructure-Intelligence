"""Read-only historical telemetry queries."""

import argparse
import json
import sqlite3

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from database.storage import DEFAULT_DB, open_database
from database.migration import schema_version


COLLECTORS = {"system", "host_health", "network"}
MAX_RESULTS = 10000


def normalize_timestamp(value):
    timestamp = datetime.fromisoformat(value)

    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must be UTC")

    return timestamp.isoformat(timespec="microseconds")


def query_history(
    collector,
    *,
    db_path=DEFAULT_DB,
    hostname=None,
    start=None,
    end=None,
    limit=1000,
):
    """Return the latest matching records in chronological order."""

    if collector not in COLLECTORS:
        raise ValueError("Unknown collector")

    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("Invalid result limit")

    start = normalize_timestamp(start) if start is not None else None
    end = normalize_timestamp(end) if end is not None else None

    if start is not None and end is not None and start >= end:
        raise ValueError("Start must precede end")

    conditions = []
    parameters = [collector]

    if hostname is not None:
        conditions.append("r.hostname = ?")
        parameters.append(hostname)

    if start is not None:
        conditions.append("r.started_at_utc >= ?")
        parameters.append(start)

    if end is not None:
        conditions.append("r.started_at_utc < ?")
        parameters.append(end)

    where = (
        "WHERE " + " AND ".join(conditions)
        if conditions else ""
    )

    parameters.append(limit + 1)

    with closing(
        open_database(db_path, read_only=True)
    ) as connection:

        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")

        if schema_version(connection) != 2:
            raise RuntimeError("Historical queries require V2")

        rows = connection.execute(f"""
            SELECT
                r.snapshot_id,
                r.hostname,
                r.started_at_utc,
                r.completed_at_utc,
                r.status AS snapshot_status,
                r.duration_seconds AS snapshot_duration,
                c.status AS collector_status,
                c.duration_seconds AS collector_duration,
                c.data_json,
                c.error_json
            FROM collection_runs AS r
            LEFT JOIN collector_results AS c
                ON r.snapshot_id = c.snapshot_id
                AND c.collector_name = ?
            {where}
            ORDER BY
                r.started_at_utc DESC,
                r.snapshot_id DESC
            LIMIT ?
        """, parameters).fetchall()

    records = []

    for row in reversed(rows[:limit]):
        record = dict(row)

        if record["collector_status"] is None:
            raise RuntimeError(
                f"Missing collector result: {record['snapshot_id']}"
            )

        data = record.pop("data_json")
        error = record.pop("error_json")

        record["data"] = json.loads(data) if data is not None else None
        record["error"] = json.loads(error) if error is not None else None

        records.append(record)

    return {
        "collector": collector,
        "hostname": hostname,
        "start": start,
        "end": end,
        "limit": limit,
        "count": len(records),
        "truncated": len(rows) > limit,
        "records": records,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "collector", choices=sorted(COLLECTORS)
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--hostname")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--limit", type=int, default=10)

    args = parser.parse_args()

    report = query_history(
        args.collector,
        db_path=args.db,
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
