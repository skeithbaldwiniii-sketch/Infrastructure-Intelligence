"""Persistent daily rollups derived exclusively from hourly archives."""

import argparse
import json

from contextlib import closing
from datetime import date, datetime, time, timedelta, UTC
from pathlib import Path

from analytics.daily import rollup_hourly
from analytics.hardware_daily import rollup_hardware
from analytics.dns_aggregation import rollup_dns
from analytics.network_aggregation import rollup_network

from database.storage import open_database
from database.archive_capacity import enforce_archive_capacity

from scripts.aggregate_archive import (
    verify_schema,
    decode_row,
)

from scripts.rehearse_aggregate_archive import (
    ARCHIVE_VERSION,
    encode_payload,
    payload_checksum,
)


def build_day(conn, hostname, day, now=None):
    """Construct a daily aggregate from 24 verified hourly records."""

    now = now if now is not None else datetime.now(UTC)

    if now.utcoffset() != timedelta(0):
        raise ValueError("Aggregation clock must be UTC")

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Invalid hostname")

    selected = date.fromisoformat(day)
    start = datetime.combine(selected, time.min, tzinfo=UTC)
    end = start + timedelta(days=1)

    if end > now:
        raise ValueError("Calendar day is not closed")

    verify_schema(conn)

    rows = conn.execute("""
        SELECT hostname, start_utc, end_utc,
               payload_json, payload_sha256
        FROM hourly_aggregates
        WHERE hostname = ?
          AND start_utc >= ?
          AND start_utc < ?
        ORDER BY start_utc
    """, (
        hostname,
        start.isoformat(),
        end.isoformat(),
    )).fetchall()

    expected = [
        (start + timedelta(hours=hour)).isoformat()
        for hour in range(24)
    ]

    actual = [row[1] for row in rows]

    if actual != expected:
        raise RuntimeError(
            f"Incomplete hourly archive: "
            f"{len(rows)} of 24 required hours"
        )

    hours = [decode_row(row) for row in rows]

    categories = {
        "system": rollup_hourly([
            hour["categories"]["system"]
            for hour in hours
        ]),
        "hardware": rollup_hardware([
            hour["categories"]["hardware"]
            for hour in hours
        ]),
        "dns": rollup_dns([
            hour["categories"]["dns"]
            for hour in hours
        ]),
    }

    for interface in ("wlan0", "tailscale0"):
        name = f"network_{interface}"

        categories[name] = rollup_network([
            hour["categories"][name]
            for hour in hours
        ])

    snapshots = sum(
        hour["source_snapshots"] for hour in hours
    )

    for name, category in categories.items():
        count = (
            category["source_snapshots"]
            if name == "system"
            else category["snapshots"]
        )

        if count != snapshots:
            raise RuntimeError(
                f"Daily category count mismatch: {name}"
            )

    source_digest = payload_checksum(
        encode_payload([
            {
                "start_utc": row[1],
                "payload_sha256": row[4],
            }
            for row in rows
        ])
    )

    return {
        "aggregate_version": ARCHIVE_VERSION,
        "aggregation": "daily_archive",
        "hostname": hostname,
        "date_utc": selected.isoformat(),
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "archived_hours": 24,
        "hours_with_snapshots": sum(
            hour["source_snapshots"] > 0
            for hour in hours
        ),
        "source_snapshots": snapshots,
        "source_hours_sha256": source_digest,
        "categories": categories,
    }


def persist_day(path, hostname, day, now=None):
    """Publish an immutable daily record transactionally."""

    path = Path(path)

    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_nlink != 1
    ):
        raise RuntimeError("Unsafe archive path")

    with closing(open_database(path)) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")

            payload = build_day(
                conn, hostname, day, now=now
            )

            enforce_archive_capacity(conn, path)

            encoded = encode_payload(payload)
            digest = payload_checksum(encoded)

            conn.execute("""
                CREATE TABLE IF NOT EXISTS daily_aggregates (
                    hostname TEXT NOT NULL,
                    date_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                        CHECK(json_valid(payload_json)),
                    payload_sha256 TEXT NOT NULL
                        CHECK(length(payload_sha256) = 64),
                    PRIMARY KEY(hostname, date_utc)
                ) STRICT, WITHOUT ROWID
            """)

            existing = conn.execute("""
                SELECT payload_json, payload_sha256
                FROM daily_aggregates
                WHERE hostname = ? AND date_utc = ?
            """, (
                hostname,
                payload["date_utc"],
            )).fetchone()

            if existing is not None:
                if payload_checksum(existing[0]) != existing[1]:
                    raise RuntimeError(
                        "Daily archive checksum mismatch"
                    )

                if existing[0] != encoded:
                    raise RuntimeError(
                        "Conflicting daily aggregate"
                    )

                outcome = "unchanged"

            else:
                conn.execute("""
                    INSERT INTO daily_aggregates
                    VALUES (?, ?, ?, ?)
                """, (
                    hostname,
                    payload["date_utc"],
                    encoded,
                    digest,
                ))

                outcome = "inserted"

    return {
        "outcome": outcome,
        "payload": payload,
    }


def read_day(path, hostname, day, now=None):
    """Verify stored daily contents against archived hourly records."""

    with closing(
        open_database(path, read_only=True)
    ) as conn:

        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")

        expected = build_day(
            conn, hostname, day, now=now
        )

        row = conn.execute("""
            SELECT payload_json, payload_sha256
            FROM daily_aggregates
            WHERE hostname = ? AND date_utc = ?
        """, (
            hostname,
            expected["date_utc"],
        )).fetchone()

        if row is None:
            raise RuntimeError("Daily aggregate not found")

        encoded, digest = row

        if payload_checksum(encoded) != digest:
            raise RuntimeError("Daily archive checksum mismatch")

        if encoded != encode_payload(expected):
            raise RuntimeError(
                "Daily aggregate differs from source hours"
            )

        return json.loads(encoded)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--date", required=True)

    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--store", action="store_true")
    actions.add_argument("--read", action="store_true")

    args = parser.parse_args()

    if args.store:
        report = persist_day(
            args.archive, args.hostname, args.date
        )

    elif args.read:
        report = read_day(
            args.archive, args.hostname, args.date
        )

    else:
        with closing(open_database(
            args.archive, read_only=True
        )) as conn:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")

            report = build_day(
                conn, args.hostname, args.date
            )

    print(json.dumps(report, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
