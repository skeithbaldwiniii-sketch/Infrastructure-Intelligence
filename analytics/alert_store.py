"""Transactional storage for shadow-mode alert checkpoints."""

import hashlib
import json
import os
import sqlite3
import shutil
import stat

from contextlib import closing, contextmanager
from pathlib import Path
from datetime import datetime, timedelta

from analytics.alert_lifecycle import (
    replay_alerts,
    initial_state,
    FAILURES_TO_OPEN,
    SUCCESSES_TO_RECOVER,
)
from analytics.connectivity import PROBES


APPLICATION_ID = 0x4949414C
SCHEMA_VERSION = 2
MAX_BATCH_SIZE = 10000
MAX_STORE_BYTES = 64 * 1024**2
MIN_FREE_BYTES = 4 * 1024**3

CHECKPOINT_FIELDS = (
    "alert_lifecycle_version",
    "mode",
    "policy",
    "replay_hostname",
    "last_processed_utc",
    "probe_states",
)


def encode(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def checksum(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def checkpoint_from(report):
    return {
        field: report[field]
        for field in CHECKPOINT_FIELDS
    }



def check_store_space(path):
    free = shutil.disk_usage(Path(path).parent).free

    if free < MIN_FREE_BYTES:
        raise RuntimeError(
            "Insufficient free space for alert storage: "
            f"{free} bytes available"
        )

    return free


def enforce_store_capacity(conn):
    page_size = conn.execute(
        "PRAGMA page_size"
    ).fetchone()[0]

    page_count = conn.execute(
        "PRAGMA page_count"
    ).fetchone()[0]

    maximum_pages = MAX_STORE_BYTES // page_size

    if maximum_pages < 1 or page_count > maximum_pages:
        raise RuntimeError(
            "Alert database allocation exceeds capacity"
        )

    effective_limit = conn.execute(
        f"PRAGMA max_page_count = {maximum_pages}"
    ).fetchone()[0]

    if effective_limit != maximum_pages:
        raise RuntimeError(
            "Unable to enforce alert database capacity"
        )


def initialize_store(path, *, hostname):
    path = Path(path).absolute()

    if not isinstance(hostname, str) or not hostname.strip():
        raise ValueError("Invalid hostname")

    check_store_space(path)

    fd = os.open(
        path,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        0o600,
    )
    os.close(fd)

    try:
        with closing(sqlite3.connect(path)) as conn, conn:
            enforce_store_capacity(conn)

            conn.executescript(f"""
                BEGIN IMMEDIATE;

                PRAGMA application_id = {APPLICATION_ID};
                PRAGMA user_version = {SCHEMA_VERSION};

                CREATE TABLE checkpoint (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    hostname TEXT NOT NULL,
                    payload TEXT NOT NULL CHECK (json_valid(payload)),
                    sha256 TEXT NOT NULL,
                    processed_snapshots INTEGER NOT NULL
                        CHECK (processed_snapshots >= 0),
                    collection_gaps INTEGER NOT NULL
                        CHECK (collection_gaps >= 0)
                ) STRICT;

                CREATE TABLE source_hours (
                    start_utc TEXT PRIMARY KEY,
                    snapshots INTEGER NOT NULL
                        CHECK (snapshots >= 0),
                    sha256 TEXT NOT NULL
                        CHECK (length(sha256) = 64)
                ) STRICT, WITHOUT ROWID;

                CREATE TABLE alert_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL
                        CHECK (event_type IN ('opened', 'recovered')),
                    observed_at_utc TEXT NOT NULL,
                    payload TEXT NOT NULL CHECK (json_valid(payload))
                ) STRICT, WITHOUT ROWID;
            """)

            payload = encode(
                checkpoint_from(replay_alerts([]))
            )

            conn.execute(
                "INSERT INTO checkpoint VALUES (1, ?, ?, ?, 0, 0)",
                (hostname, payload, checksum(payload)),
            )

    except Exception:
        path.unlink(missing_ok=True)
        raise


@contextmanager
def open_store(path, *, read_only=False):
    path = Path(path).absolute()
    info = path.lstat()

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise RuntimeError("Unsafe alert store file")

    mode = "ro" if read_only else "rw"

    with closing(sqlite3.connect(
        f"{path.as_uri()}?mode={mode}",
        uri=True,
        timeout=5,
    )) as conn:
        app_id = conn.execute(
            "PRAGMA application_id"
        ).fetchone()[0]

        version = conn.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        if app_id != APPLICATION_ID or version != SCHEMA_VERSION:
            raise RuntimeError("Incompatible alert store")

        if read_only:
            conn.execute("PRAGMA query_only = ON")

        yield conn



def parse_utc(value):
    if not isinstance(value, str):
        raise RuntimeError("Invalid alert timestamp")

    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise RuntimeError("Invalid alert timestamp") from exc

    if timestamp.utcoffset() != timedelta(0):
        raise RuntimeError("Alert timestamp must be UTC")

    return timestamp


def validate_checkpoint_states(checkpoint):
    cursor = checkpoint["last_processed_utc"]

    if cursor is None:
        if any(
            state != initial_state()
            for state in checkpoint["probe_states"].values()
        ):
            raise RuntimeError("Invalid empty checkpoint state")

        return

    last = parse_utc(cursor)

    for name, state in checkpoint["probe_states"].items():
        label = state["state"]
        outcome = state["last_outcome"]

        failures = state["consecutive_failures"]
        successes = state["consecutive_successes"]

        for field in (
            "consecutive_failures",
            "consecutive_successes",
            "unknown_observations",
            "interrupted_sequences",
        ):
            value = state[field]

            if type(value) is not int or value < 0:
                raise RuntimeError(
                    f"Invalid checkpoint counter: {name}/{field}"
                )

        first = state["first_failure_utc"]
        opened = state["opened_at_utc"]

        if first is not None and parse_utc(first) > last:
            raise RuntimeError("Failure timestamp exceeds cursor")

        if opened is not None:
            opened_time = parse_utc(opened)

            if (
                first is None
                or parse_utc(first) >= opened_time
                or opened_time > last
            ):
                raise RuntimeError("Invalid checkpoint opening time")

        if label == "normal":
            valid = (
                failures == 0
                and successes == 0
                and first is None
                and opened is None
                and outcome in ("success", "unknown")
            )

        elif label == "pending":
            valid = (
                0 < failures < FAILURES_TO_OPEN
                and successes == 0
                and first is not None
                and opened is None
                and outcome == "failure"
            )

        elif label == "open":
            valid = (
                opened is not None
                and successes == 0
                and outcome in ("failure", "unknown")
                and (
                    (outcome == "failure" and failures > 0)
                    or (outcome == "unknown" and failures == 0)
                )
            )

        elif label == "recovering":
            valid = (
                opened is not None
                and failures == 0
                and 0 < successes < SUCCESSES_TO_RECOVER
                and outcome == "success"
            )

        else:
            valid = False

        if not valid:
            raise RuntimeError(
                f"Invalid checkpoint state: {name}/{label}"
            )


def audit_event_history(conn, hostname, checkpoint):
    active = {}
    previous = {}

    cursor = checkpoint["last_processed_utc"]

    rows = conn.execute("""
        SELECT event_id, event_type,
               observed_at_utc, payload
        FROM alert_events
        ORDER BY observed_at_utc, event_id
    """)

    for event_id, event_type, observed, payload in rows:
        if checksum(payload) != event_id:
            raise RuntimeError("Alert event checksum mismatch")

        event = json.loads(payload)
        probe = event.get("probe")

        if (
            event.get("hostname") != hostname
            or probe not in PROBES
            or event.get("event_type") != event_type
            or event.get("observed_at_utc") != observed
        ):
            raise RuntimeError("Alert event identity mismatch")

        timestamp = parse_utc(observed)

        if cursor is None or timestamp > parse_utc(cursor):
            raise RuntimeError("Alert event exceeds checkpoint cursor")

        if probe in previous and timestamp <= previous[probe]:
            raise RuntimeError("Invalid alert event chronology")

        previous[probe] = timestamp

        first = parse_utc(event.get("first_failure_utc"))
        opened = parse_utc(event.get("opened_at_utc"))

        if first >= opened or opened > timestamp:
            raise RuntimeError("Invalid alert event timestamps")

        if event_type == "opened":
            if probe in active or opened != timestamp:
                raise RuntimeError("Invalid alert opening transition")

            active[probe] = (
                event["first_failure_utc"],
                event["opened_at_utc"],
            )

        elif event_type == "recovered":
            expected = (
                event["first_failure_utc"],
                event["opened_at_utc"],
            )

            if active.get(probe) != expected or opened >= timestamp:
                raise RuntimeError("Invalid alert recovery transition")

            del active[probe]

        else:
            raise RuntimeError("Unknown alert event type")

    expected_active = {
        probe: (
            state["first_failure_utc"],
            state["opened_at_utc"],
        )
        for probe, state in checkpoint["probe_states"].items()
        if state["opened_at_utc"] is not None
    }

    if active != expected_active:
        raise RuntimeError("Alert history and checkpoint mismatch")


def load_checkpoint(conn):
    row = conn.execute("""
        SELECT hostname, payload, sha256,
               processed_snapshots, collection_gaps
        FROM checkpoint WHERE id = 1
    """).fetchone()

    if row is None:
        raise RuntimeError("Checkpoint missing")

    hostname, payload, digest, processed, gaps = row

    if checksum(payload) != digest:
        raise RuntimeError("Checkpoint checksum mismatch")

    checkpoint = json.loads(payload)

    if checkpoint["replay_hostname"] not in (None, hostname):
        raise RuntimeError("Checkpoint hostname mismatch")

    replay_alerts([], resume_from=checkpoint)
    validate_checkpoint_states(checkpoint)

    if (
        (processed == 0) !=
        (checkpoint["last_processed_utc"] is None)
        or gaps > max(0, processed - 1)
    ):
        raise RuntimeError("Invalid checkpoint observation totals")

    return hostname, checkpoint, processed, gaps


def summarize_store(conn):
    hostname, checkpoint, processed, gaps = load_checkpoint(conn)

    audit_event_history(conn, hostname, checkpoint)

    counts = dict(conn.execute("""
        SELECT event_type, COUNT(*)
        FROM alert_events
        GROUP BY event_type
    """))

    opened = counts.get("opened", 0)
    recovered = counts.get("recovered", 0)

    unresolved = sum(
        state["opened_at_utc"] is not None
        for state in checkpoint["probe_states"].values()
    )

    if opened - recovered != unresolved:
        raise RuntimeError("Alert event balance mismatch")

    return {
        "alert_store_version": SCHEMA_VERSION,
        "mode": "persistent_shadow",
        "hostname": hostname,
        "processed_snapshots": processed,
        "collection_gaps": gaps,
        "alerts_opened": opened,
        "alerts_recovered": recovered,
        "unresolved_alerts": unresolved,
        "stored_events": opened + recovered,
        "last_processed_utc": checkpoint["last_processed_utc"],
        "probe_states": checkpoint["probe_states"],
        **source_summary(
            conn,
            processed,
            checkpoint["last_processed_utc"],
        ),
        "notifications_sent": 0,
    }


def inspect_store(path):
    with open_store(path, read_only=True) as conn:
        conn.execute("BEGIN")
        return summarize_store(conn)



def source_manifest(records, *, hostname, start):
    first = parse_utc(start)

    if first.minute or first.second or first.microsecond:
        raise ValueError("Source window must start on an hour")

    last = first + timedelta(hours=1)

    records = list(records)

    if len(records) > MAX_BATCH_SIZE:
        raise ValueError("Source window exceeds batch limit")

    identities = set()
    previous = None

    for record in records:
        if record["hostname"] != hostname:
            raise ValueError("Source hostname mismatch")

        timestamp = parse_utc(record["started_at_utc"])

        if not first <= timestamp < last:
            raise ValueError("Observation outside source hour")

        if previous is not None and timestamp <= previous:
            raise ValueError("Source observations not chronological")

        identity = record.get("snapshot_id")

        if (
            not isinstance(identity, str)
            or not identity
            or identity in identities
        ):
            raise ValueError("Invalid source snapshot identity")

        identities.add(identity)
        previous = timestamp

    return (
        first.isoformat(),
        len(records),
        checksum(encode(records)),
    )


def source_summary(conn, processed, cursor):
    rows = conn.execute("""
        SELECT start_utc, snapshots, sha256
        FROM source_hours
        ORDER BY start_utc
    """).fetchall()

    first = None
    end = None
    total = 0

    for start, count, digest in rows:
        timestamp = parse_utc(start)

        if timestamp.minute or timestamp.second or timestamp.microsecond:
            raise RuntimeError("Invalid stored source hour")

        if end is not None and timestamp != end:
            raise RuntimeError("Nonconsecutive source history")

        if any(char not in "0123456789abcdef" for char in digest):
            raise RuntimeError("Invalid source fingerprint")

        if first is None:
            first = timestamp

        end = timestamp + timedelta(hours=1)
        total += count

    if rows and total != processed:
        raise RuntimeError("Source observation count mismatch")

    if rows and cursor is not None:
        if not first <= parse_utc(cursor) < end:
            raise RuntimeError("Cursor outside source history")

    return {
        "verified_source_hours": len(rows),
        "first_source_hour_utc": (
            first.isoformat() if first else None
        ),
        "source_end_utc": (
            end.isoformat() if end else None
        ),
    }


def prepare_source_hour(
    conn,
    records,
    *,
    hostname,
    processed,
    source_hour,
    previous_records,
):
    previous = conn.execute("""
        SELECT start_utc, snapshots, sha256
        FROM source_hours
        ORDER BY start_utc DESC
        LIMIT 1
    """).fetchone()

    if source_hour is None:
        if previous is not None or previous_records is not None:
            raise RuntimeError("Guarded source hour required")

        return None

    manifest = source_manifest(
        records,
        hostname=hostname,
        start=source_hour,
    )

    if previous is None:
        if processed:
            raise RuntimeError("Existing unguarded alert history")

        if previous_records is not None:
            raise ValueError("Unexpected preceding source records")

    else:
        expected = (
            parse_utc(previous[0]) + timedelta(hours=1)
        ).isoformat()

        if manifest[0] != expected:
            raise RuntimeError("Next consecutive source hour required")

        if previous_records is None:
            raise RuntimeError("Preceding source verification required")

        actual = source_manifest(
            previous_records,
            hostname=hostname,
            start=previous[0],
        )

        if actual != previous:
            raise RuntimeError("Previously processed source hour changed")

    return manifest


def audit_source_hour(path, *, start, records):
    with open_store(path, read_only=True) as conn:
        conn.execute("BEGIN")

        report = summarize_store(conn)

        manifest = source_manifest(
            records,
            hostname=report["hostname"],
            start=start,
        )

        stored = conn.execute("""
            SELECT start_utc, snapshots, sha256
            FROM source_hours
            WHERE start_utc = ?
        """, (manifest[0],)).fetchone()

        if stored is None:
            raise RuntimeError("Source hour has not been processed")

        if manifest != stored:
            raise RuntimeError("Previously processed source hour changed")

        return {
            "start_utc": manifest[0],
            "snapshots": manifest[1],
            "sha256": manifest[2],
            "verified": True,
        }


def apply_batch(
    path,
    records,
    *,
    source_hour=None,
    previous_records=None,
):
    records = list(records)

    if len(records) > MAX_BATCH_SIZE:
        raise ValueError("Alert batch exceeds maximum size")

    with open_store(path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")

        check_store_space(path)
        enforce_store_capacity(conn)

        hostname, checkpoint, processed, gaps = load_checkpoint(conn)

        # Reject inconsistent existing state before advancing.
        summarize_store(conn)

        manifest = prepare_source_hour(
            conn,
            records,
            hostname=hostname,
            processed=processed,
            source_hour=source_hour,
            previous_records=previous_records,
        )

        if any(
            record["hostname"] != hostname
            for record in records
        ):
            raise ValueError("Unexpected observation hostname")

        report = replay_alerts(
            records,
            resume_from=checkpoint,
            max_events=len(records) * len(PROBES),
        )

        expected_events = (
            report["alerts_opened"]
            + report["alerts_recovered"]
        )

        if len(report["events"]) != expected_events:
            raise RuntimeError("Incomplete alert event output")

        for event in report["events"]:
            payload = encode({
                "hostname": hostname,
                **event,
            })

            conn.execute("""
                INSERT INTO alert_events
                VALUES (?, ?, ?, ?)
            """, (
                checksum(payload),
                event["event_type"],
                event["observed_at_utc"],
                payload,
            ))

        payload = encode(checkpoint_from(report))

        conn.execute("""
            UPDATE checkpoint
            SET payload = ?,
                sha256 = ?,
                processed_snapshots = ?,
                collection_gaps = ?
            WHERE id = 1
        """, (
            payload,
            checksum(payload),
            processed + report["source_snapshots"],
            gaps + report["collection_gaps"],
        ))

        if manifest is not None:
            conn.execute(
                "INSERT INTO source_hours VALUES (?, ?, ?)",
                manifest,
            )

        result = summarize_store(conn)

    return {
        **result,
        "batch_snapshots": report["source_snapshots"],
        "batch_events": expected_events,
    }
