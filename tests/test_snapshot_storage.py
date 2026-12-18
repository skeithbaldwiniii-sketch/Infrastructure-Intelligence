"""Regression tests for transactional snapshot persistence."""

import sqlite3

from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from database import migration
from database import snapshot_storage as storage
from database.storage import initialize_database


@pytest.fixture
def candidate_db(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from database import capacity

    # Keep storage tests independent of host filesystem capacity.
    monkeypatch.setattr(
        capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=8 * 1024**3),
    )

    source = tmp_path / "source.sqlite3"

    initialize_database(source)

    report = migration.rehearse_migration(source)

    return Path(report["candidate"])


@pytest.fixture
def observation():
    timestamp = "2026-12-15T12:00:00.000000+00:00"

    collectors = {}

    for name in ("system", "host_health", "network"):
        collectors[name] = {
            "status": "collected",
            "duration_seconds": 1.0,
            "error": None,
            "data": {
                "schema_version": 1,
                "hostname": "test-host",
                "timestamp_utc": timestamp,
            },
        }

    collectors["system"]["data"].update({
        "cpu_percent": 15.0,
        "cpu_logical_cores": 4,
        "memory_total_bytes": 4000,
        "memory_available_bytes": 3600,
        "memory_used_bytes": 400,
        "memory_percent": 10.0,
        "swap_total_bytes": 2000,
        "swap_used_bytes": 0,
        "swap_percent": 0.0,
        "disk_mountpoint": "/",
        "disk_total_bytes": 10000,
        "disk_used_bytes": 3500,
        "disk_free_bytes": 6000,
        "disk_percent": 36.8,
        "uptime_seconds": 3600,
    })

    from collectors.host_health import decode_throttle_flags

    collectors["host_health"]["data"].update({
        "hardware": {
            "temperature_c": 41.0,
            "throttle_raw": "0x0",
            "throttle_flags": decode_throttle_flags(0),
            "errors": {},
        },
        "services": {
            "ssh.service": {
                "load_state": "loaded",
                "active_state": "active",
                "sub_state": "running",
                "error": None,
            },
        },
    })

    collectors["network"]["data"].update({
        "boot_time_epoch": 1797290000,
        "collection_duration_seconds": 1.0,
        "gateway": {
            "target": "192.0.2.1",
            "status": "ok",
            "packets_sent": 3,
            "packets_received": 3,
            "packet_loss_percent": 0.0,
            "latency_avg_ms": 5.0,
            "error": None,
        },
        "external_ipv4": {
            "target": "1.1.1.1",
            "port": 443,
            "status": "ok",
            "latency_ms": 25.0,
            "error": None,
        },
        "external_ipv6": {
            "target": "2606:4700:4700::1111",
            "port": 443,
            "status": "ok",
            "latency_ms": 30.0,
            "error": None,
        },
        "local_dns": {
            "server": "127.0.0.1",
            "domain": "example.com",
            "status": "ok",
            "response_code": "NOERROR",
            "query_time_ms": 3,
            "stale_answer": False,
            "error": None,
        },
        "external_dns": {
            "server": "1.1.1.1",
            "domain": "example.com",
            "status": "ok",
            "response_code": "NOERROR",
            "query_time_ms": 25,
            "stale_answer": False,
            "error": None,
        },
        "interfaces": {
            "wlan0": {
                "bytes_sent": 1000,
                "bytes_received": 2000,
                "packets_sent": 10,
                "packets_received": 20,
                "errors_in": 0,
                "errors_out": 0,
                "drops_in": 0,
                "drops_out": 0,
            },
        },
    })

    return {
        "schema_version": 1,
        "snapshot_id": str(uuid4()),
        "hostname": "test-host",
        "started_at_utc": timestamp,
        "completed_at_utc": timestamp,
        "duration_seconds": 3.0,
        "status": "complete",
        "collection_summary": {
            "total": 3,
            "successful": 3,
            "failed": 0,
        },
        "collectors": collectors,
    }


def test_complete_snapshot_roundtrip(candidate_db, observation):
    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    restored = storage.read_snapshot(
        identifier, candidate_db
    )

    assert restored == observation

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 1
    assert summary["collector_results"] == 3
    assert summary["integrity"] == "ok"


@pytest.mark.parametrize("fail_count", [1, 3])
def test_failed_collectors_preserved(
    candidate_db, observation, fail_count
):
    names = list(observation["collectors"])

    for name in names[:fail_count]:
        observation["collectors"][name] = {
            "status": "failed",
            "data": None,
            "duration_seconds": 1.0,
            "error": {
                "type": "RuntimeError",
                "message": "Simulated failure",
            },
        }

    observation["status"] = (
        "failed" if fail_count == 3 else "partial"
    )

    observation["collection_summary"] = {
        "total": 3,
        "successful": 3 - fail_count,
        "failed": fail_count,
    }

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    restored = storage.read_snapshot(
        identifier, candidate_db
    )

    assert restored == observation

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 1
    assert summary["collector_results"] == 3


def test_duplicate_snapshot_rejected(candidate_db, observation):
    storage.store_snapshot(observation, candidate_db)

    with pytest.raises(sqlite3.IntegrityError):
        storage.store_snapshot(observation, candidate_db)

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 1
    assert summary["collector_results"] == 3


def test_invalid_summary_rejected(candidate_db, observation):
    observation["collection_summary"]["failed"] = 1

    with pytest.raises(ValueError):
        storage.store_snapshot(observation, candidate_db)

    assert storage.candidate_summary(
        candidate_db
    )["collection_runs"] == 0


def test_missing_collector_rejected(candidate_db, observation):
    del observation["collectors"]["network"]

    with pytest.raises(ValueError):
        storage.store_snapshot(observation, candidate_db)


def test_hostname_mismatch_rejected(candidate_db, observation):
    observation["collectors"]["system"]["data"][
        "hostname"
    ] = "different-host"

    with pytest.raises(ValueError):
        storage.store_snapshot(observation, candidate_db)


def test_nonfinite_measurement_rejected(candidate_db, observation):
    observation["collectors"]["system"]["data"][
        "cpu_percent"
    ] = float("nan")

    with pytest.raises(ValueError):
        storage.store_snapshot(observation, candidate_db)


def test_transaction_rollback(candidate_db, observation):
    # Force a failure after the parent and earlier children
    # have been inserted into this disposable database.
    with closing(
        sqlite3.connect(candidate_db)
    ) as connection:
        with connection:
            connection.execute(
                """
                CREATE TRIGGER simulated_failure
                BEFORE INSERT ON collector_results
                WHEN NEW.collector_name = 'network'
                BEGIN
                    SELECT RAISE(
                        ABORT, 'Simulated write failure'
                    );
                END
                """
            )

    with pytest.raises(sqlite3.IntegrityError):
        storage.store_snapshot(observation, candidate_db)

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 0
    assert summary["collector_results"] == 0


def test_v1_database_rejected(tmp_path, observation):
    path = tmp_path / "v1.sqlite3"

    initialize_database(path)

    before = path.read_bytes()

    with pytest.raises(RuntimeError):
        storage.store_snapshot(observation, path)

    assert path.read_bytes() == before


def test_missing_database_not_created(tmp_path, observation):
    path = tmp_path / "missing.sqlite3"

    with pytest.raises(FileNotFoundError):
        storage.store_snapshot(observation, path)

    assert not path.exists()


def test_production_database_protected(observation):
    with pytest.raises(RuntimeError):
        storage.store_snapshot(
            observation, storage.DEFAULT_DB
        )


def test_unhealthy_probe_is_preserved(candidate_db, observation):
    observation["collectors"]["network"]["data"][
        "gateway"
    ].update({
        "status": "failed",
        "packets_received": 0,
        "packet_loss_percent": 100.0,
        "latency_avg_ms": None,
    })

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    restored = storage.read_snapshot(
        identifier, candidate_db
    )

    assert restored["status"] == "complete"

    assert restored["collectors"]["network"]["data"][
        "gateway"
    ]["status"] == "failed"


def test_capacity_failure_preserves_database(
    candidate_db, observation, monkeypatch
):
    from types import SimpleNamespace
    from database import capacity

    monkeypatch.setattr(
        capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=0),
    )

    with pytest.raises(capacity.CapacityError):
        storage.store_snapshot(
            observation, candidate_db
        )

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 0
    assert summary["collector_results"] == 0


def test_retention_dry_run(candidate_db, observation):
    from datetime import datetime, timedelta
    from database.retention import maintain_retention

    storage.store_snapshot(observation, candidate_db)

    now = datetime.fromisoformat(
        observation["started_at_utc"]
    ) + timedelta(days=91)

    before = candidate_db.read_bytes()

    report = maintain_retention(
        candidate_db, now=now
    )

    assert report["eligible_snapshots"] == 1
    assert report["deleted_snapshots"] == 0
    assert report["mode"] == "DRY_RUN"
    assert candidate_db.read_bytes() == before


def test_retention_cutoff_and_cascade(
    candidate_db, observation
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from database.retention import maintain_retention

    older = deepcopy(observation)

    older["snapshot_id"] = str(uuid4())

    for field in ("started_at_utc", "completed_at_utc"):
        older[field] = (
            datetime.fromisoformat(older[field])
            - timedelta(seconds=1)
        ).isoformat(timespec="microseconds")

    for collector in older["collectors"].values():
        data = collector["data"]
        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            - timedelta(seconds=1)
        ).isoformat(timespec="microseconds")

    storage.store_snapshot(older, candidate_db)
    storage.store_snapshot(observation, candidate_db)

    now = datetime.fromisoformat(
        observation["started_at_utc"]
    ) + timedelta(days=90)

    report = maintain_retention(
        candidate_db,
        now=now,
        apply=True,
    )

    assert report["deleted_snapshots"] == 1

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 1
    assert summary["collector_results"] == 3
    assert summary["foreign_key_check"] == "ok"

    assert storage.read_snapshot(
        observation["snapshot_id"],
        candidate_db,
    ) == observation

    with pytest.raises(KeyError):
        storage.read_snapshot(
            older["snapshot_id"],
            candidate_db,
        )


def test_retention_batch_limit(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from database.retention import maintain_retention

    storage.store_snapshot(observation, candidate_db)

    observation["snapshot_id"] = str(uuid4())

    storage.store_snapshot(observation, candidate_db)

    now = datetime.fromisoformat(
        observation["started_at_utc"]
    ) + timedelta(days=91)

    report = maintain_retention(
        candidate_db,
        now=now,
        batch_size=1,
        apply=True,
    )

    assert report["eligible_snapshots"] == 2
    assert report["deleted_snapshots"] == 1
    assert report["remaining_expired_snapshots"] == 1


def test_retention_production_database_protected():
    from database.retention import maintain_retention

    with pytest.raises(RuntimeError):
        maintain_retention(
            storage.DEFAULT_DB,
            apply=True,
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("cpu_percent", 150.0),
        ("cpu_percent", True),
        ("cpu_logical_cores", 0),
        ("memory_percent", -1.0),
        ("memory_used_bytes", 401),
        ("swap_used_bytes", 2001),
        ("disk_free_bytes", 7000),
    ],
)
def test_invalid_system_measurement_rejected(
    candidate_db, observation, field, value
):
    observation["collectors"]["system"]["data"][
        field
    ] = value

    before = candidate_db.read_bytes()

    with pytest.raises(ValueError):
        storage.store_snapshot(
            observation, candidate_db
        )

    assert candidate_db.read_bytes() == before

    summary = storage.candidate_summary(candidate_db)

    assert summary["collection_runs"] == 0
    assert summary["collector_results"] == 0


def test_missing_system_measurement_rejected(
    candidate_db, observation
):
    del observation["collectors"]["system"]["data"][
        "memory_total_bytes"
    ]

    before = candidate_db.read_bytes()

    with pytest.raises(ValueError):
        storage.store_snapshot(
            observation, candidate_db
        )

    assert candidate_db.read_bytes() == before


@pytest.mark.parametrize(
    "collector,path,value",
    [
        ("host_health", ("hardware", "temperature_c"), None),
        ("host_health", ("hardware", "temperature_c"), -300.0),
        ("host_health", ("hardware", "throttle_raw"), "0x1"),
        ("host_health", (
            "services", "ssh.service", "active_state"
        ), None),
        ("network", ("boot_time_epoch",), -1),
        ("network", ("gateway", "packet_loss_percent"), 150.0),
        ("network", ("gateway", "packets_received"), 4),
        ("network", ("external_ipv4", "latency_ms"), -10.0),
        ("network", ("external_ipv6", "target"), "1.1.1.1"),
        ("network", ("local_dns", "response_code"), "SERVFAIL"),
        ("network", ("external_dns", "stale_answer"), "false"),
        ("network", ("interfaces", "wlan0", "bytes_sent"), -1),
    ],
)
def test_invalid_diagnostic_measurement(
    candidate_db, observation, collector, path, value
):
    storage.validate_snapshot(observation)

    data = observation["collectors"][collector]["data"]

    for key in path[:-1]:
        data = data[key]

    data[path[-1]] = value

    before = candidate_db.read_bytes()

    with pytest.raises(ValueError):
        storage.store_snapshot(
            observation, candidate_db
        )

    assert candidate_db.read_bytes() == before


def test_degraded_infrastructure_is_preserved(
    candidate_db, observation
):
    from collectors.host_health import decode_throttle_flags

    health = observation["collectors"]["host_health"]["data"]

    health["hardware"].update({
        "temperature_c": 85.0,
        "throttle_raw": "0x4",
        "throttle_flags": decode_throttle_flags(4),
    })

    health["services"]["ssh.service"].update({
        "active_state": "failed",
        "sub_state": "failed",
    })

    network = observation["collectors"]["network"]["data"]

    network["external_ipv6"].update({
        "status": "failed",
        "latency_ms": None,
        "error": "Network unreachable",
    })

    network["local_dns"].update({
        "stale_answer": True,
    })

    network["external_dns"].update({
        "status": "failed",
        "response_code": "SERVFAIL",
    })

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    assert storage.read_snapshot(
        identifier, candidate_db
    ) == observation


def test_unavailable_diagnostics_are_preserved(
    candidate_db, observation
):
    health = observation["collectors"]["host_health"]["data"]

    health["hardware"].update({
        "temperature_c": None,
        "throttle_raw": None,
        "throttle_flags": None,
        "errors": {
            "temperature": "Command unavailable",
            "throttling": "Command unavailable",
        },
    })

    health["services"]["ssh.service"] = {
        "load_state": None,
        "active_state": None,
        "sub_state": None,
        "error": "Command timed out",
    }

    network = observation["collectors"]["network"]["data"]

    network["gateway"].update({
        "status": "unknown",
        "packets_sent": None,
        "packets_received": None,
        "packet_loss_percent": None,
        "latency_avg_ms": None,
        "error": "Ping unavailable",
    })

    network["local_dns"].update({
        "status": "unknown",
        "response_code": None,
        "query_time_ms": None,
        "stale_answer": None,
        "error": "Command timed out",
    })

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    assert storage.read_snapshot(
        identifier, candidate_db
    ) == observation


def test_authorized_production_roundtrip(
    candidate_db, observation, monkeypatch
):
    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)

    identifier = storage.store_snapshot(
        observation,
        candidate_db,
        allow_production=True,
    )

    restored = storage.read_snapshot(
        identifier,
        candidate_db,
        allow_production=True,
    )

    assert restored == observation


def test_production_authorization_required(
    candidate_db, observation, monkeypatch
):
    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)

    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError):
        storage.store_snapshot(observation, candidate_db)

    assert candidate_db.read_bytes() == before


@pytest.mark.parametrize("alias_type", ["symlink", "hardlink"])
def test_authorized_production_alias_rejected(
    candidate_db, observation, monkeypatch, alias_type
):
    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)

    alias = candidate_db.parent / "alias.sqlite3"

    if alias_type == "symlink":
        alias.symlink_to(candidate_db)
    else:
        alias.hardlink_to(candidate_db)

    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError, match="alias"):
        storage.store_snapshot(
            observation,
            alias,
            allow_production=True,
        )

    assert candidate_db.read_bytes() == before


def test_production_flag_rejects_candidate(
    candidate_db, observation
):
    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError):
        storage.store_snapshot(
            observation,
            candidate_db,
            allow_production=True,
        )

    assert candidate_db.read_bytes() == before


def test_authorized_production_v1_rejected(
    tmp_path, observation, monkeypatch
):
    path = tmp_path / "production_v1.sqlite3"

    initialize_database(path)

    monkeypatch.setattr(storage, "DEFAULT_DB", path)

    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="requires database V2"):
        storage.store_snapshot(
            observation,
            path,
            allow_production=True,
        )

    assert path.read_bytes() == before


@pytest.mark.parametrize("apply", [False, True])
def test_production_retention_remains_disabled(
    candidate_db, monkeypatch, apply
):
    from database.retention import maintain_retention

    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)

    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError):
        maintain_retention(candidate_db, apply=apply)

    assert candidate_db.read_bytes() == before


def test_authorized_production_capacity_enforced(
    candidate_db, observation, monkeypatch
):
    from types import SimpleNamespace
    from database import capacity

    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)

    monkeypatch.setattr(
        capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=0),
    )

    before = candidate_db.read_bytes()

    with pytest.raises(capacity.CapacityError):
        storage.store_snapshot(
            observation,
            candidate_db,
            allow_production=True,
        )

    assert candidate_db.read_bytes() == before


def test_runner_dry_run(
    candidate_db, observation, monkeypatch
):
    from scripts import collect_telemetry as runner

    monkeypatch.setattr(
        runner, "collect_snapshot", lambda: observation
    )

    before = candidate_db.read_bytes()
    report = runner.run_once()

    assert report["stored"] is False
    assert candidate_db.read_bytes() == before


def test_runner_authorized_record(
    candidate_db, observation, monkeypatch
):
    from scripts import collect_telemetry as runner

    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)
    monkeypatch.setattr(runner, "DEFAULT_DB", candidate_db)

    monkeypatch.setattr(
        runner, "collect_snapshot", lambda: observation
    )

    report = runner.run_once(record=True)

    assert report["stored"] is True

    restored = storage.read_snapshot(
        report["snapshot_id"],
        candidate_db,
        allow_production=True,
    )

    assert restored == observation


@pytest.mark.parametrize("fail_count", [1, 3])
def test_runner_records_failed_collections(
    candidate_db, observation, monkeypatch,
    capsys, fail_count
):
    import json
    from scripts import collect_telemetry as runner

    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)
    monkeypatch.setattr(runner, "DEFAULT_DB", candidate_db)

    names = list(observation["collectors"])

    for name in names[:fail_count]:
        observation["collectors"][name] = {
            "status": "failed",
            "data": None,
            "duration_seconds": 1.0,
            "error": {
                "type": "RuntimeError",
                "message": "Simulated failure",
            },
        }

    observation["status"] = (
        "failed" if fail_count == 3 else "partial"
    )

    observation["collection_summary"] = {
        "total": 3,
        "successful": 3 - fail_count,
        "failed": fail_count,
    }

    monkeypatch.setattr(
        runner, "collect_snapshot", lambda: observation
    )

    assert runner.main(["--record"]) == 1

    report = json.loads(capsys.readouterr().out)

    assert report["stored"] is True

    restored = storage.read_snapshot(
        report["snapshot_id"],
        candidate_db,
        allow_production=True,
    )

    assert restored == observation


def test_runner_rejects_invalid_measurements(
    candidate_db, observation, monkeypatch
):
    from scripts import collect_telemetry as runner

    monkeypatch.setattr(storage, "DEFAULT_DB", candidate_db)
    monkeypatch.setattr(runner, "DEFAULT_DB", candidate_db)

    observation["collectors"]["system"]["data"][
        "cpu_percent"
    ] = 150.0

    monkeypatch.setattr(
        runner, "collect_snapshot", lambda: observation
    )

    before = candidate_db.read_bytes()

    with pytest.raises(ValueError):
        runner.run_once(record=True)

    assert candidate_db.read_bytes() == before


def test_runner_missing_database_preflight(
    tmp_path, monkeypatch
):
    from scripts import collect_telemetry as runner

    path = tmp_path / "missing.sqlite3"

    monkeypatch.setattr(storage, "DEFAULT_DB", path)
    monkeypatch.setattr(runner, "DEFAULT_DB", path)

    monkeypatch.setattr(
        runner,
        "collect_snapshot",
        lambda: pytest.fail("Collection should not start"),
    )

    with pytest.raises(FileNotFoundError):
        runner.run_once(record=True)

    assert not path.exists()


def test_history_roundtrip(candidate_db, observation):
    from analytics.history import query_history

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    report = query_history("system", db_path=candidate_db)

    assert report["count"] == 1
    assert report["truncated"] is False
    assert report["records"][0]["snapshot_id"] == observation["snapshot_id"]
    assert report["records"][0]["data"] == observation["collectors"]["system"]["data"]
    assert candidate_db.read_bytes() == before


def test_history_preserves_failure(candidate_db, observation):
    from analytics.history import query_history

    observation["collectors"]["system"] = {
        "status": "failed",
        "duration_seconds": 1.0,
        "data": None,
        "error": {
            "type": "RuntimeError",
            "message": "Test failure",
        },
    }

    observation["status"] = "partial"
    observation["collection_summary"] = {
        "total": 3,
        "successful": 2,
        "failed": 1,
    }

    storage.store_snapshot(observation, candidate_db)

    report = query_history("system", db_path=candidate_db)
    record = report["records"][0]

    assert record["snapshot_status"] == "partial"
    assert record["collector_status"] == "failed"
    assert record["data"] is None
    assert record["error"]["message"] == "Test failure"


def test_history_filters(candidate_db, observation):
    from analytics.history import query_history

    storage.store_snapshot(observation, candidate_db)

    timestamp = observation["started_at_utc"]

    matching = query_history(
        "system",
        db_path=candidate_db,
        hostname=observation["hostname"],
        start=timestamp,
    )

    assert matching["count"] == 1

    excluded = query_history(
        "system",
        db_path=candidate_db,
        end=timestamp,
    )

    assert excluded["count"] == 0

    wrong_host = query_history(
        "system",
        db_path=candidate_db,
        hostname="nonexistent-host",
    )

    assert wrong_host["count"] == 0


def test_history_latest_limit(candidate_db, observation):
    from analytics.history import query_history
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    storage.store_snapshot(observation, candidate_db)

    later = deepcopy(observation)
    later["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        later[key] = (
            datetime.fromisoformat(later[key])
            + timedelta(minutes=1)
        ).isoformat(timespec="microseconds")

    for result in later["collectors"].values():
        if result["data"] is not None:
            data = result["data"]
            data["timestamp_utc"] = (
                datetime.fromisoformat(data["timestamp_utc"])
                + timedelta(minutes=1)
            ).isoformat(timespec="microseconds")

    storage.store_snapshot(later, candidate_db)

    report = query_history(
        "system", db_path=candidate_db, limit=1
    )

    assert report["count"] == 1
    assert report["truncated"] is True
    assert report["records"][0]["snapshot_id"] == later["snapshot_id"]

    report = query_history(
        "system", db_path=candidate_db, limit=2
    )

    assert report["truncated"] is False
    assert [
        row["snapshot_id"] for row in report["records"]
    ] == [observation["snapshot_id"], later["snapshot_id"]]


@pytest.mark.parametrize(
    "collector, options",
    [
        ("invalid", {}),
        ("system", {"limit": 0}),
        ("system", {"start": "2026-12-15T12:00:00"}),
        ("system", {
            "start": "2026-12-16T00:00:00+00:00",
            "end": "2026-12-15T00:00:00+00:00",
        }),
    ],
)
def test_history_invalid_filters(candidate_db, collector, options):
    from analytics.history import query_history

    with pytest.raises(ValueError):
        query_history(collector, db_path=candidate_db, **options)


def test_history_v1_rejected(tmp_path):
    from analytics.history import query_history

    path = tmp_path / "legacy.sqlite3"

    initialize_database(path)

    with pytest.raises(RuntimeError, match="require V2"):
        query_history("system", db_path=path)


def test_history_missing_database(tmp_path):
    from analytics.history import query_history

    path = tmp_path / "missing.sqlite3"

    with pytest.raises(Exception) as exc:
        query_history("system", db_path=path)

    import sqlite3
    assert isinstance(exc.value, sqlite3.OperationalError)
    assert not path.exists()


def test_system_descriptive_statistics():
    from analytics.system import describe

    report = describe([10, 20, None, 30])

    assert report["samples"] == 3
    assert report["missing"] == 1
    assert report["minimum"] == 10
    assert report["maximum"] == 30
    assert report["mean"] == 20
    assert report["median"] == 20
    assert report["standard_deviation"] == pytest.approx(8.164966)
    assert report["latest_available"] == 30


def test_system_statistics_unavailable():
    from analytics.system import describe

    report = describe([None, None])

    assert report["samples"] == 0
    assert report["missing"] == 2
    assert report["mean"] is None
    assert report["latest_available"] is None


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "15"])
def test_system_statistics_invalid_value(value):
    from analytics.system import describe

    with pytest.raises(ValueError):
        describe([value])


def test_system_summary_roundtrip(candidate_db, observation):
    from analytics.system import summarize_system

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    report = summarize_system(
        db_path=candidate_db,
        hostname=observation["hostname"],
        end="2026-12-16T00:00:00+00:00",
    )

    assert report["snapshots"] == 1
    assert report["metrics"]["cpu_percent"]["mean"] == 15.0
    assert report["metrics"]["temperature_c"]["mean"] == 41.0
    assert report["system_collector_failures"] == 0
    assert candidate_db.read_bytes() == before


def test_system_summary_partial_snapshot(candidate_db, observation):
    from analytics.system import summarize_system

    observation["collectors"]["system"] = {
        "status": "failed",
        "duration_seconds": 1.0,
        "data": None,
        "error": {
            "type": "RuntimeError",
            "message": "Simulated collection failure",
        },
    }

    observation["status"] = "partial"
    observation["collection_summary"] = {
        "total": 3,
        "successful": 2,
        "failed": 1,
    }

    storage.store_snapshot(observation, candidate_db)

    report = summarize_system(
        db_path=candidate_db,
        hostname=observation["hostname"],
        end="2026-12-16T00:00:00+00:00",
    )

    assert report["snapshots"] == 1
    assert report["system_collector_failures"] == 1
    assert report["metrics"]["cpu_percent"]["samples"] == 0
    assert report["metrics"]["cpu_percent"]["missing"] == 1
    assert report["metrics"]["cpu_percent"]["mean"] is None
    assert report["metrics"]["temperature_c"]["mean"] == 41.0


def test_system_summary_empty_database(candidate_db):
    from analytics.system import summarize_system

    report = summarize_system(
        db_path=candidate_db,
        hostname="nonexistent-host",
    )

    assert report["snapshots"] == 0
    assert report["first_observation"] is None
    assert report["last_observation"] is None
    assert report["metrics"]["cpu_percent"]["mean"] is None


def test_system_summary_misaligned_history(
    candidate_db, observation, monkeypatch
):
    from analytics import system

    storage.store_snapshot(observation, candidate_db)

    original = system.query_history

    def mismatched(collector, **options):
        report = original(collector, **options)

        if collector == "host_health":
            report["records"] = []

        return report

    monkeypatch.setattr(system, "query_history", mismatched)

    with pytest.raises(RuntimeError, match="not aligned"):
        system.summarize_system(
            db_path=candidate_db,
            hostname=observation["hostname"],
            end="2026-12-16T00:00:00+00:00",
        )


def test_dns_summary_roundtrip(candidate_db, observation):
    from analytics.dns import summarize_dns

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    report = summarize_dns(
        db_path=candidate_db,
        hostname=observation["hostname"],
    )

    assert report["snapshots"] == 1

    for name in ("local_dns", "external_dns"):
        probe = report["probes"][name]

        assert probe["outcomes"]["ok"] == 1
        assert probe["success_rate_percent"] == 100

        expected = observation["collectors"]["network"][
            "data"
        ][name]["query_time_ms"]

        assert probe["successful_response_latency_ms"][
            "mean"
        ] == expected

    assert candidate_db.read_bytes() == before


def test_availability_summary_roundtrip(
    candidate_db, observation
):
    from analytics.availability import summarize_availability

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    report = summarize_availability(
        db_path=candidate_db,
        hostname=observation["hostname"],
    )

    assert report["snapshots"] == 1

    assert report["collection"][
        "recorded_completion_rate_percent"
    ] == 100

    assert report["services"]["ssh.service"][
        "expected_state_rate_percent"
    ] == 100

    assert report["collection"]["gap_count"] == 0
    assert candidate_db.read_bytes() == before


def test_online_backup_roundtrip(
    candidate_db, observation, tmp_path
):
    from scripts.production_backup import create_backup
    from scripts.rehearse_backup import checksum

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    before = candidate_db.read_bytes()

    report = create_backup(
        candidate_db, tmp_path / "rolling"
    )

    from pathlib import Path

    bundle = Path(report["backup_directory"])
    backup = bundle / "telemetry.sqlite3"

    assert report["status"] == "verified"
    assert checksum(backup) == report["sha256"]
    assert report["verification"]["collection_runs"] == 1

    assert storage.read_snapshot(
        identifier, backup
    ) == observation

    assert backup.stat().st_mode & 0o777 == 0o600
    assert bundle.stat().st_mode & 0o777 == 0o700
    assert candidate_db.read_bytes() == before


def test_online_backup_changing_source(
    candidate_db, observation, tmp_path, monkeypatch
):
    from copy import deepcopy
    from uuid import uuid4
    from pathlib import Path
    from scripts import production_backup as backup

    storage.store_snapshot(observation, candidate_db)

    original_inspection = backup.inspect_database

    def inspect_after_source_change(destination):
        later = deepcopy(observation)
        later["snapshot_id"] = str(uuid4())

        storage.store_snapshot(later, candidate_db)

        return original_inspection(destination)

    monkeypatch.setattr(
        backup,
        "inspect_database",
        inspect_after_source_change,
    )

    report = backup.create_backup(
        candidate_db, tmp_path / "rolling"
    )

    assert report["status"] == "verified"
    assert report["verification"]["collection_runs"] == 1

    assert original_inspection(candidate_db)[
        "collection_runs"
    ] == 2


def test_online_backup_verification_failure(
    candidate_db, tmp_path, monkeypatch
):
    from scripts import production_backup as backup

    root = tmp_path / "rolling"
    before = candidate_db.read_bytes()

    def fail_inspection(path):
        raise RuntimeError("Simulated verification failure")

    monkeypatch.setattr(
        backup, "inspect_database", fail_inspection
    )

    with pytest.raises(
        RuntimeError, match="Simulated verification failure"
    ):
        backup.create_backup(candidate_db, root)

    assert list(root.iterdir()) == []
    assert candidate_db.read_bytes() == before


def test_online_backup_low_capacity(
    candidate_db, tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from scripts import production_backup as backup

    monkeypatch.setattr(
        backup.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=0),
    )

    root = tmp_path / "rolling"

    with pytest.raises(backup.CapacityError):
        backup.create_backup(candidate_db, root)

    assert list(root.iterdir()) == []


def test_online_backup_preserves_previous_copy(
    candidate_db, tmp_path
):
    from pathlib import Path
    from scripts.production_backup import create_backup
    from scripts.rehearse_backup import checksum

    root = tmp_path / "rolling"

    first = create_backup(candidate_db, root)
    second = create_backup(candidate_db, root)

    assert first["backup_directory"] != second["backup_directory"]

    for report in (first, second):
        path = (
            Path(report["backup_directory"])
            / "telemetry.sqlite3"
        )

        assert checksum(path) == report["sha256"]

    assert len(list(root.iterdir())) == 2


def test_online_backup_restore(
    candidate_db, observation, tmp_path
):
    from pathlib import Path
    from scripts.production_backup import create_backup
    from scripts.rehearse_backup import backup_new

    identifier = storage.store_snapshot(
        observation, candidate_db
    )

    report = create_backup(
        candidate_db, tmp_path / "rolling"
    )

    backup = (
        Path(report["backup_directory"])
        / "telemetry.sqlite3"
    )

    restored = tmp_path / "restored.sqlite3"

    inspection = backup_new(backup, restored)

    assert inspection["collection_runs"] == 1

    assert storage.read_snapshot(
        identifier, restored
    ) == observation


def test_backup_rotation_dry_run(
    candidate_db, tmp_path
):
    from pathlib import Path
    from scripts.production_backup import create_backup
    from scripts.backup_rotation import rotate_backups

    root = tmp_path / "rolling"

    bundles = [
        Path(create_backup(
            candidate_db, root
        )["backup_directory"]).name
        for _ in range(4)
    ]

    report = rotate_backups(root)

    assert report["mode"] == "DRY_RUN"
    assert report["verified_backups"] == 4
    assert report["eligible_for_removal"] == [bundles[0]]
    assert report["deleted"] == []
    assert len(list(root.iterdir())) == 4


def test_backup_rotation_apply(
    candidate_db, tmp_path
):
    from pathlib import Path
    from scripts.production_backup import create_backup
    from scripts.backup_rotation import rotate_backups

    root = tmp_path / "rolling"

    bundles = [
        Path(create_backup(
            candidate_db, root
        )["backup_directory"])
        for _ in range(4)
    ]

    report = rotate_backups(root, apply=True)

    assert report["deleted"] == [bundles[0].name]
    assert not bundles[0].exists()
    assert all(path.exists() for path in bundles[1:])

    assert rotate_backups(root)["verified_backups"] == 3


def test_backup_rotation_corruption_blocks_deletion(
    candidate_db, tmp_path
):
    from pathlib import Path
    from scripts.production_backup import create_backup
    from scripts.backup_rotation import rotate_backups

    root = tmp_path / "rolling"

    bundles = [
        Path(create_backup(
            candidate_db, root
        )["backup_directory"])
        for _ in range(4)
    ]

    (bundles[-1] / "SHA256SUMS").write_text("invalid")

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        rotate_backups(root, apply=True)

    assert all(path.exists() for path in bundles)


def test_backup_rotation_ignores_unmanaged_files(
    candidate_db, tmp_path
):
    from scripts.production_backup import create_backup
    from scripts.backup_rotation import rotate_backups

    root = tmp_path / "rolling"

    create_backup(candidate_db, root)

    protected = root / "migration_backup"
    protected.mkdir()

    marker = protected / "preserve.txt"
    marker.write_text("Do not delete")

    pending = root / ".pending_test"
    pending.mkdir()

    report = rotate_backups(root, apply=True)

    assert report["deleted"] == []
    assert marker.read_text() == "Do not delete"
    assert pending.exists()


def test_backup_rotation_minimum_copies(
    candidate_db, tmp_path
):
    from scripts.production_backup import create_backup
    from scripts.backup_rotation import rotate_backups

    root = tmp_path / "rolling"

    create_backup(candidate_db, root)

    with pytest.raises(ValueError):
        rotate_backups(root, keep=2, apply=True)

    assert len(list(root.iterdir())) == 1


def test_production_retention_dry_run(
    candidate_db, observation, monkeypatch
):
    from datetime import datetime, UTC
    from database.retention import maintain_retention

    storage.store_snapshot(observation, candidate_db)

    monkeypatch.setattr(
        storage, "DEFAULT_DB", candidate_db
    )

    before = candidate_db.read_bytes()

    report = maintain_retention(
        candidate_db,
        production_dry_run=True,
        now=datetime(2027, 4, 1, tzinfo=UTC),
    )

    assert report["mode"] == "DRY_RUN"
    assert report["eligible_snapshots"] == 1
    assert report["deleted_snapshots"] == 0
    assert report["remaining_expired_snapshots"] == 1
    assert report["batch_size"] == 2000
    assert candidate_db.read_bytes() == before


def test_production_retention_apply_blocked(
    candidate_db, monkeypatch
):
    from database.retention import maintain_retention

    monkeypatch.setattr(
        storage, "DEFAULT_DB", candidate_db
    )

    before = candidate_db.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="Production retention deletion is not authorized",
    ):
        maintain_retention(
            candidate_db,
            production_dry_run=True,
            apply=True,
        )

    assert candidate_db.read_bytes() == before


def test_production_retention_requires_authorization(
    candidate_db, monkeypatch
):
    from database.retention import maintain_retention

    monkeypatch.setattr(
        storage, "DEFAULT_DB", candidate_db
    )

    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError):
        maintain_retention(candidate_db)

    assert candidate_db.read_bytes() == before


def test_production_retention_flag_rejects_candidate(
    candidate_db
):
    from database.retention import maintain_retention

    before = candidate_db.read_bytes()

    with pytest.raises(RuntimeError):
        maintain_retention(
            candidate_db,
            production_dry_run=True,
        )

    assert candidate_db.read_bytes() == before


def test_capacity_report_read_only(candidate_db):
    from database.capacity_report import report_capacity

    before = candidate_db.read_bytes()

    report = report_capacity(candidate_db)

    assert report["status"] == "healthy"
    assert report["allocated_database_bytes"] > 0

    assert report["allocated_database_bytes"] == (
        report["occupied_database_bytes"]
        + report["reusable_database_bytes"]
    )

    assert report["filesystem_reserve_satisfied"] is True
    assert report["backup_space_preflight_satisfied"] is True
    assert candidate_db.read_bytes() == before


@pytest.mark.parametrize(
    "free_gib, expected_status, reserve, backup",
    [
        (3, "critical", False, False),
        (5, "warning", True, False),
        (6, "healthy", True, True),
    ],
)
def test_capacity_report_free_space(
    candidate_db, monkeypatch,
    free_gib, expected_status, reserve, backup,
):
    from types import SimpleNamespace
    from database import capacity_report

    monkeypatch.setattr(
        capacity_report.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(
            free=free_gib * 1024 ** 3
        ),
    )

    report = capacity_report.report_capacity(candidate_db)

    assert report["status"] == expected_status
    assert report["filesystem_reserve_satisfied"] is reserve
    assert report["backup_space_preflight_satisfied"] is backup


def test_capacity_report_allocation_warning(
    candidate_db, monkeypatch
):
    from database import capacity_report

    monkeypatch.setattr(
        capacity_report, "WARNING_DATABASE_BYTES", 1
    )

    report = capacity_report.report_capacity(candidate_db)

    assert report["status"] == "warning"

    assert "database_allocation_warning" in report["warnings"]


def test_capacity_report_rejects_legacy(tmp_path):
    from database.capacity_report import report_capacity

    path = tmp_path / "legacy.sqlite3"
    initialize_database(path)

    with pytest.raises(RuntimeError, match="requires V2"):
        report_capacity(path)


def test_hourly_aggregation_roundtrip(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.aggregation import summarize_hourly

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    end = start + timedelta(hours=2)

    report = summarize_hourly(
        db_path=candidate_db,
        hostname=observation["hostname"],
        start=start.isoformat(),
        end=end.isoformat(),
    )

    assert report["source_snapshots"] == 1
    assert len(report["buckets"]) == 2

    first, second = report["buckets"]

    assert first["snapshots"] == 1
    assert first["metrics"]["cpu_percent"]["count"] == 1

    assert first["metrics"]["cpu_percent"]["mean"] == (
        observation["collectors"]["system"]["data"][
            "cpu_percent"
        ]
    )

    assert second["snapshots"] == 0
    assert second["metrics"]["cpu_percent"]["mean"] is None

    assert candidate_db.read_bytes() == before


def test_hourly_aggregation_failed_collector(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.aggregation import summarize_hourly

    observation["collectors"]["system"] = {
        "status": "failed",
        "data": None,
        "duration_seconds": 1.0,
        "error": {
            "type": "RuntimeError",
            "message": "Simulated failure",
        },
    }

    observation["status"] = "partial"

    observation["collection_summary"] = {
        "total": 3,
        "successful": 2,
        "failed": 1,
    }

    storage.store_snapshot(observation, candidate_db)

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    report = summarize_hourly(
        db_path=candidate_db,
        hostname=observation["hostname"],
        start=start.isoformat(),
        end=(start + timedelta(hours=1)).isoformat(),
    )

    bucket = report["buckets"][0]

    assert bucket["snapshots"] == 1
    assert bucket["system_collector_failures"] == 1
    assert bucket["snapshot_statuses"]["partial"] == 1
    assert bucket["metrics"]["cpu_percent"]["count"] == 0
    assert bucket["metrics"]["cpu_percent"]["missing"] == 1
    assert bucket["metrics"]["cpu_percent"]["mean"] is None


def test_daily_aggregation_roundtrip(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.daily import summarize_daily

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    timestamp = datetime.fromisoformat(
        observation["started_at_utc"]
    )

    report = summarize_daily(
        day=timestamp.date().isoformat(),
        hostname=observation["hostname"],
        db_path=candidate_db,
        now=timestamp + timedelta(days=2),
    )

    assert report["calendar_day_closed"] is True
    assert report["source_snapshots"] == 1
    assert report["hours_included"] == 24
    assert report["hours_with_snapshots"] == 1
    assert report["hours_without_snapshots"] == 23

    cpu = report["metrics"]["cpu_percent"]

    assert cpu["count"] == 1
    assert cpu["missing"] == 0

    assert cpu["mean"] == observation[
        "collectors"
    ]["system"]["data"]["cpu_percent"]

    assert candidate_db.read_bytes() == before


def test_hourly_hardware_aggregation_roundtrip(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.hardware_aggregation import (
        summarize_hourly_hardware,
    )

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0,
        second=0,
        microsecond=0,
    )

    report = summarize_hourly_hardware(
        db_path=candidate_db,
        hostname=observation["hostname"],
        start=start.isoformat(),
        end=(start + timedelta(hours=2)).isoformat(),
    )

    assert report["source_snapshots"] == 1

    first, second = report["buckets"]

    assert first["snapshots"] == 1
    assert first["temperature_c"]["count"] == 1

    assert first["temperature_c"]["mean"] == (
        observation["collectors"]["host_health"]["data"]
        ["hardware"]["temperature_c"]
    )

    assert first["services"]["ssh.service"][
        "expected_state_rate_percent"
    ] == 100

    assert second["snapshots"] == 0
    assert second["temperature_c"]["mean"] is None

    assert candidate_db.read_bytes() == before


def test_daily_hardware_aggregation_roundtrip(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.hardware_daily import (
        summarize_daily_hardware,
    )

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    timestamp = datetime.fromisoformat(
        observation["started_at_utc"]
    )

    report = summarize_daily_hardware(
        db_path=candidate_db,
        hostname=observation["hostname"],
        day=timestamp.date().isoformat(),
        now=timestamp + timedelta(days=2),
    )

    assert report["calendar_day_closed"] is True
    assert report["snapshots"] == 1
    assert report["hours_included"] == 24
    assert report["hours_with_snapshots"] == 1
    assert report["hours_without_snapshots"] == 23

    assert report["temperature_c"]["count"] == 1

    assert report["temperature_c"]["mean"] == (
        observation["collectors"]["host_health"]["data"]
        ["hardware"]["temperature_c"]
    )

    ssh = report["services"]["ssh.service"]

    assert ssh["observations"] == 1
    assert ssh["expected_state_rate_percent"] == 100
    assert ssh["latest_outcome"] == "expected"

    assert candidate_db.read_bytes() == before


def test_dns_aggregation_roundtrip(
    candidate_db, observation
):
    from datetime import datetime, timedelta
    from analytics.dns_aggregation import (
        summarize_hourly_dns,
        summarize_daily_dns,
    )

    storage.store_snapshot(observation, candidate_db)

    before = candidate_db.read_bytes()

    timestamp = datetime.fromisoformat(
        observation["started_at_utc"]
    )

    start = timestamp.replace(
        minute=0, second=0, microsecond=0
    )

    hourly = summarize_hourly_dns(
        db_path=candidate_db,
        hostname=observation["hostname"],
        start=start.isoformat(),
        end=(start + timedelta(hours=2)).isoformat(),
    )

    daily = summarize_daily_dns(
        db_path=candidate_db,
        hostname=observation["hostname"],
        day=timestamp.date().isoformat(),
        now=timestamp + timedelta(days=2),
    )

    assert hourly["source_snapshots"] == 1
    assert daily["snapshots"] == 1
    assert daily["hours_included"] == 24
    assert daily["hours_without_snapshots"] == 23

    for name in ("local_dns", "external_dns"):
        first = hourly["buckets"][0]["probes"][name]
        combined = daily["probes"][name]

        assert first == combined
        assert combined["success_rate_percent"] == 100
        assert combined["latency_ms"]["count"] == 1

        assert combined["latency_ms"]["mean"] == (
            observation["collectors"]["network"]["data"]
            [name]["query_time_ms"]
        )

    assert candidate_db.read_bytes() == before


def test_network_aggregation_roundtrip(
    candidate_db, observation
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from analytics.network_aggregation import (
        summarize_hourly_network,
        summarize_daily_network,
    )

    second = deepcopy(observation)
    second["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        second[key] = (
            datetime.fromisoformat(second[key])
            + timedelta(seconds=60)
        ).isoformat()

    for collector in second["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(seconds=60)
        ).isoformat()

    interface = second["collectors"]["network"]["data"][
        "interfaces"
    ]["wlan0"]

    interface["bytes_received"] += 6000
    interface["bytes_sent"] += 3000

    storage.store_snapshot(observation, candidate_db)
    storage.store_snapshot(second, candidate_db)

    before = candidate_db.read_bytes()

    timestamp = datetime.fromisoformat(
        observation["started_at_utc"]
    )

    start = timestamp.replace(
        minute=0, second=0, microsecond=0
    )

    hourly = summarize_hourly_network(
        db_path=candidate_db,
        hostname=observation["hostname"],
        interface="wlan0",
        start=start.isoformat(),
        end=(start + timedelta(hours=2)).isoformat(),
    )

    daily = summarize_daily_network(
        db_path=candidate_db,
        hostname=observation["hostname"],
        interface="wlan0",
        day=timestamp.date().isoformat(),
        now=timestamp + timedelta(days=2),
    )

    assert hourly["source_snapshots"] == 2

    assert daily["snapshots"] == 2
    assert daily["valid_intervals"] == 1
    assert daily["unpaired_snapshots"] == 1
    assert daily["received_bytes"] == 6000
    assert daily["sent_bytes"] == 3000
    assert daily["observed_seconds"] == 60
    assert daily["weighted_download_bps"] == 800
    assert daily["weighted_upload_bps"] == 400

    assert candidate_db.read_bytes() == before


def test_aggregate_archive_roundtrip(
    candidate_db, observation, tmp_path
):
    from datetime import datetime, timedelta
    from pathlib import Path

    from scripts.production_backup import create_backup
    from scripts.rehearse_backup import checksum
    from scripts.rehearse_aggregate_archive import (
        create_archive,
        read_archive,
    )

    storage.store_snapshot(observation, candidate_db)

    backup = create_backup(
        candidate_db, tmp_path / "rolling"
    )

    bundle = Path(backup["backup_directory"])
    source = bundle / "telemetry.sqlite3"
    before = checksum(source)

    archive = tmp_path / "aggregate.sqlite3"

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0, second=0, microsecond=0
    )

    report = create_archive(
        bundle=bundle,
        archive=archive,
        hostname=observation["hostname"],
        start=start.isoformat(),
        now=start + timedelta(days=2),
    )

    assert report["status"] == "verified"
    assert report["source_snapshots"] == 1
    assert report["roundtrip_verified"] is True

    restored = read_archive(archive)

    assert restored["source_database_sha256"] == before
    assert len(restored["categories"]) == 5

    for bucket in restored["categories"].values():
        assert bucket["snapshots"] == 1

    assert restored["categories"]["system"][
        "metrics"
    ]["cpu_percent"]["mean"] == observation[
        "collectors"
    ]["system"]["data"]["cpu_percent"]

    assert checksum(source) == before
    assert archive.stat().st_mode & 0o777 == 0o600


def test_aggregate_archive_prevents_overwrite(tmp_path):
    from scripts.rehearse_aggregate_archive import write_archive

    archive = tmp_path / "existing.sqlite3"
    archive.write_bytes(b"preserve this file")

    with pytest.raises(FileExistsError):
        write_archive(archive, {})

    assert archive.read_bytes() == b"preserve this file"


def test_aggregate_archive_rejects_open_hour():
    from datetime import datetime, UTC
    from scripts.rehearse_aggregate_archive import build_hour

    with pytest.raises(ValueError, match="hour is not closed"):
        build_hour(
            None,
            "test-host",
            "2026-12-16T01:00:00+00:00",
            now=datetime(2026, 12, 16, 1, 30, tzinfo=UTC),
        )


def test_aggregate_archive_detects_corruption(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from database import archive_capacity

    monkeypatch.setattr(
        archive_capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=8 * 1024**3),
    )

    from contextlib import closing
    import sqlite3

    from scripts.rehearse_aggregate_archive import (
        write_archive,
        read_archive,
    )

    archive = tmp_path / "aggregate.sqlite3"

    payload = {
        "hostname": "test-host",
        "start_utc": "2026-12-16T00:00:00+00:00",
        "end_utc": "2026-12-16T01:00:00+00:00",
        "source_snapshots": 1,
    }

    write_archive(archive, payload)

    with closing(sqlite3.connect(archive)) as conn:
        with conn:
            conn.execute("""
                UPDATE hourly_aggregates
                SET payload_json = '{}'
            """)

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        read_archive(archive)


@pytest.fixture
def incremental_archive(
    candidate_db, observation, tmp_path
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from scripts.rehearse_backup import checksum
    from scripts.rehearse_aggregate_archive import (
        build_hour,
        write_archive,
    )

    second = deepcopy(observation)
    second["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        second[key] = (
            datetime.fromisoformat(second[key])
            + timedelta(hours=1)
        ).isoformat()

    for collector in second["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(hours=1)
        ).isoformat()

    storage.store_snapshot(observation, candidate_db)
    storage.store_snapshot(second, candidate_db)

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0, second=0, microsecond=0
    )

    digest = checksum(candidate_db)

    payloads = []

    for offset in (0, 1):
        hour = start + timedelta(hours=offset)

        payload = build_hour(
            candidate_db,
            observation["hostname"],
            hour.isoformat(),
            now=start + timedelta(days=2),
        )

        payload["source_database_sha256"] = digest
        payloads.append(payload)

    archive = tmp_path / "incremental.sqlite3"

    write_archive(archive, payloads[0])

    return archive, payloads[0], payloads[1]


def test_incremental_archive_insert(incremental_archive):
    from scripts.aggregate_archive import (
        append_hour,
        read_hours,
    )

    archive, first, second = incremental_archive

    assert append_hour(archive, second) == "inserted"

    assert read_hours(archive) == [first, second]


def test_incremental_archive_idempotent(incremental_archive):
    from scripts.aggregate_archive import (
        append_hour,
        read_hours,
    )

    archive, first, _ = incremental_archive

    before = archive.read_bytes()

    assert append_hour(archive, first) == "unchanged"
    assert read_hours(archive) == [first]
    assert archive.read_bytes() == before


def test_incremental_archive_conflict(incremental_archive):
    from copy import deepcopy
    from scripts.aggregate_archive import append_hour

    archive, first, _ = incremental_archive

    conflict = deepcopy(first)
    conflict["source_database_sha256"] = "f" * 64

    before = archive.read_bytes()

    with pytest.raises(
        RuntimeError, match="Conflicting aggregate"
    ):
        append_hour(archive, conflict)

    assert archive.read_bytes() == before


def test_incremental_archive_category_mismatch(
    incremental_archive
):
    from copy import deepcopy
    from scripts.aggregate_archive import append_hour

    archive, _, second = incremental_archive

    invalid = deepcopy(second)

    invalid["categories"]["system"]["snapshots"] += 1

    before = archive.read_bytes()

    with pytest.raises(
        ValueError, match="category mismatch"
    ):
        append_hour(archive, invalid)

    assert archive.read_bytes() == before


def test_incremental_archive_rejects_raw_database(
    candidate_db, incremental_archive
):
    from scripts.aggregate_archive import append_hour

    _, first, _ = incremental_archive

    before = candidate_db.read_bytes()

    with pytest.raises(
        RuntimeError, match="Unsupported aggregate archive"
    ):
        append_hour(candidate_db, first)

    assert candidate_db.read_bytes() == before


def test_incremental_archive_detects_corruption(
    incremental_archive
):
    import sqlite3
    from contextlib import closing

    from scripts.aggregate_archive import (
        append_hour,
        read_hours,
    )

    archive, first, _ = incremental_archive

    with closing(sqlite3.connect(archive)) as conn:
        with conn:
            conn.execute("""
                UPDATE hourly_aggregates
                SET payload_json = '{}'
            """)

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        read_hours(archive)

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        append_hour(archive, first)


def test_incremental_archive_incomplete_source(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from pathlib import Path

    from scripts.production_backup import create_backup
    from scripts.aggregate_archive import archive_from_bundle

    archive, _, second = incremental_archive

    backup = create_backup(
        candidate_db, tmp_path / "rolling"
    )

    start = datetime.fromisoformat(
        second["start_utc"]
    )

    before = archive.read_bytes()

    with pytest.raises(
        RuntimeError, match="does not extend through hour end"
    ):
        archive_from_bundle(
            bundle=Path(backup["backup_directory"]),
            archive=archive,
            hostname=second["hostname"],
            start=start.isoformat(),
            now=start + timedelta(days=2),
        )

    assert archive.read_bytes() == before


@pytest.fixture
def complete_daily_archive(candidate_db, incremental_archive):
    from datetime import datetime, timedelta
    from scripts.aggregate_archive import append_hour
    from scripts.rehearse_aggregate_archive import build_hour
    from scripts.rehearse_backup import checksum

    archive, first, second = incremental_archive

    append_hour(archive, second)

    start = datetime.fromisoformat(first["start_utc"])
    midnight = start.replace(hour=0)
    now = midnight + timedelta(days=2)

    before = checksum(candidate_db)

    existing = {
        first["start_utc"],
        second["start_utc"],
    }

    for offset in range(24):
        hour = midnight + timedelta(hours=offset)

        if hour.isoformat() in existing:
            continue

        payload = build_hour(
            candidate_db,
            first["hostname"],
            hour.isoformat(),
            now=now,
        )

        payload["source_database_sha256"] = before

        append_hour(archive, payload)

    assert checksum(candidate_db) == before

    return (
        archive,
        first["hostname"],
        midnight.date().isoformat(),
        now,
    )


def test_daily_archive_roundtrip(complete_daily_archive):
    from scripts.archive_daily import persist_day, read_day

    archive, hostname, day, now = complete_daily_archive

    result = persist_day(
        archive, hostname, day, now=now
    )

    assert result["outcome"] == "inserted"

    payload = result["payload"]

    assert payload["archived_hours"] == 24
    assert payload["hours_with_snapshots"] == 2
    assert payload["source_snapshots"] == 2

    assert payload["categories"]["system"][
        "hours_without_snapshots"
    ] == 22

    assert payload["categories"]["system"][
        "metrics"
    ]["cpu_percent"]["count"] == 2

    assert read_day(
        archive, hostname, day, now=now
    ) == payload


def test_daily_archive_idempotent(complete_daily_archive):
    from scripts.archive_daily import persist_day

    archive, hostname, day, now = complete_daily_archive

    first = persist_day(
        archive, hostname, day, now=now
    )

    before = archive.read_bytes()

    second = persist_day(
        archive, hostname, day, now=now
    )

    assert second["outcome"] == "unchanged"
    assert first["payload"] == second["payload"]
    assert archive.read_bytes() == before


def test_daily_archive_missing_hours(incremental_archive):
    from datetime import datetime, timedelta
    from scripts.archive_daily import persist_day

    archive, first, _ = incremental_archive

    timestamp = datetime.fromisoformat(first["start_utc"])

    before = archive.read_bytes()

    with pytest.raises(
        RuntimeError, match="Incomplete hourly archive"
    ):
        persist_day(
            archive,
            first["hostname"],
            timestamp.date().isoformat(),
            now=timestamp + timedelta(days=2),
        )

    assert archive.read_bytes() == before


def test_daily_archive_rejects_open_day(incremental_archive):
    from datetime import datetime
    from scripts.archive_daily import persist_day

    archive, first, _ = incremental_archive

    timestamp = datetime.fromisoformat(first["start_utc"])

    before = archive.read_bytes()

    with pytest.raises(
        ValueError, match="Calendar day is not closed"
    ):
        persist_day(
            archive,
            first["hostname"],
            timestamp.date().isoformat(),
            now=timestamp,
        )

    assert archive.read_bytes() == before


def test_daily_archive_detects_corruption(complete_daily_archive):
    import sqlite3
    from contextlib import closing

    from scripts.archive_daily import persist_day, read_day

    archive, hostname, day, now = complete_daily_archive

    persist_day(archive, hostname, day, now=now)

    with closing(sqlite3.connect(archive)) as conn:
        with conn:
            conn.execute("""
                UPDATE daily_aggregates
                SET payload_json = '{}'
            """)

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        read_day(archive, hostname, day, now=now)

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        persist_day(archive, hostname, day, now=now)


def test_window_extract_roundtrip(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta

    from scripts.extract_aggregate_window import extract_hour
    from scripts.rehearse_aggregate_archive import build_hour

    _, first, _ = incremental_archive

    start = datetime.fromisoformat(first["start_utc"])
    now = start + timedelta(days=2)

    destination = tmp_path / "extract.sqlite3"
    before = candidate_db.read_bytes()

    report = extract_hour(
        source=candidate_db,
        destination=destination,
        hostname=first["hostname"],
        start=start.isoformat(),
        now=now,
    )

    assert report["source_snapshots"] == 1
    assert report["extracted_snapshots"] == 1
    assert report["extracted_collector_results"] == 3
    assert report["preceding_snapshot_included"] is False

    original = build_hour(
        candidate_db, first["hostname"],
        start.isoformat(), now=now,
    )

    extracted = build_hour(
        destination, first["hostname"],
        start.isoformat(), now=now,
    )

    assert original == extracted
    assert candidate_db.read_bytes() == before
    assert destination.stat().st_mode & 0o777 == 0o600


def test_window_extract_preceding_snapshot(
    candidate_db, incremental_archive, observation, tmp_path
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from scripts.extract_aggregate_window import extract_hour
    from scripts.rehearse_aggregate_archive import build_hour

    _, first, second = incremental_archive

    third = deepcopy(observation)
    third["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        third[key] = (
            datetime.fromisoformat(third[key])
            + timedelta(hours=2)
        ).isoformat()

    for collector in third["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(hours=2)
        ).isoformat()

    storage.store_snapshot(third, candidate_db)

    start = datetime.fromisoformat(second["start_utc"])
    now = start + timedelta(days=2)

    destination = tmp_path / "extract.sqlite3"
    before = candidate_db.read_bytes()

    report = extract_hour(
        source=candidate_db,
        destination=destination,
        hostname=second["hostname"],
        start=start.isoformat(),
        now=now,
    )

    assert report["source_snapshots"] == 1
    assert report["extracted_snapshots"] == 2
    assert report["extracted_collector_results"] == 6
    assert report["preceding_snapshot_included"] is True

    original = build_hour(
        candidate_db, second["hostname"],
        start.isoformat(), now=now,
    )

    extracted = build_hour(
        destination, second["hostname"],
        start.isoformat(), now=now,
    )

    assert original == extracted
    assert candidate_db.read_bytes() == before


def test_window_extract_incomplete_source(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from scripts.extract_aggregate_window import extract_hour

    _, _, second = incremental_archive

    destination = tmp_path / "extract.sqlite3"
    start = datetime.fromisoformat(second["start_utc"])

    with pytest.raises(
        RuntimeError, match="does not extend through hour end"
    ):
        extract_hour(
            source=candidate_db,
            destination=destination,
            hostname=second["hostname"],
            start=start.isoformat(),
            now=start + timedelta(days=2),
        )

    assert not destination.exists()


def test_window_extract_prevents_overwrite(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from scripts.extract_aggregate_window import extract_hour

    _, first, _ = incremental_archive

    destination = tmp_path / "existing.sqlite3"
    destination.write_bytes(b"preserve existing file")

    start = datetime.fromisoformat(first["start_utc"])

    with pytest.raises(FileExistsError):
        extract_hour(
            source=candidate_db,
            destination=destination,
            hostname=first["hostname"],
            start=start.isoformat(),
            now=start + timedelta(days=2),
        )

    assert destination.read_bytes() == b"preserve existing file"


def test_window_extract_empty_hour(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from scripts.extract_aggregate_window import extract_hour

    _, first, _ = incremental_archive

    start = (
        datetime.fromisoformat(first["start_utc"])
        - timedelta(hours=1)
    )

    destination = tmp_path / "extract.sqlite3"

    report = extract_hour(
        source=candidate_db,
        destination=destination,
        hostname=first["hostname"],
        start=start.isoformat(),
        now=start + timedelta(days=2),
    )

    assert report["source_snapshots"] == 0
    assert report["extracted_snapshots"] == 0
    assert report["extracted_collector_results"] == 0


def test_window_provenance_matches_extract(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from scripts.extract_aggregate_window import extract_hour
    from scripts.window_provenance import fingerprint_window

    _, first, _ = incremental_archive

    start = datetime.fromisoformat(first["start_utc"])
    destination = tmp_path / "extract.sqlite3"

    options = {
        "hostname": first["hostname"],
        "start": first["start_utc"],
    }

    before = candidate_db.read_bytes()

    original = fingerprint_window(
        source=candidate_db, **options
    )

    report = extract_hour(
        source=candidate_db,
        destination=destination,
        now=start + timedelta(days=2),
        **options,
    )

    extracted = fingerprint_window(
        source=destination, **options
    )

    assert original == extracted
    assert report["window_provenance"] == extracted
    assert original["source_snapshots"] == 1
    assert candidate_db.read_bytes() == before


def test_window_provenance_ignores_later_snapshots(
    candidate_db, observation
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from scripts.window_provenance import fingerprint_window

    storage.store_snapshot(observation, candidate_db)

    start = datetime.fromisoformat(
        observation["started_at_utc"]
    ).replace(
        minute=0, second=0, microsecond=0
    )

    options = {
        "source": candidate_db,
        "hostname": observation["hostname"],
        "start": start.isoformat(),
    }

    before = fingerprint_window(**options)

    later = deepcopy(observation)
    later["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        later[key] = (
            datetime.fromisoformat(later[key])
            + timedelta(hours=2)
        ).isoformat()

    for collector in later["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(hours=2)
        ).isoformat()

    storage.store_snapshot(later, candidate_db)

    assert fingerprint_window(**options) == before


def test_window_provenance_detects_changed_measurements(
    candidate_db, incremental_archive, observation
):
    import sqlite3
    from contextlib import closing
    from scripts.window_provenance import fingerprint_window

    _, first, _ = incremental_archive

    options = {
        "source": candidate_db,
        "hostname": first["hostname"],
        "start": first["start_utc"],
    }

    before = fingerprint_window(**options)

    with closing(sqlite3.connect(candidate_db)) as conn:
        with conn:
            conn.execute("""
                UPDATE collector_results
                SET data_json = json_set(
                    data_json, '$.cpu_percent', 16.0
                )
                WHERE snapshot_id = ?
                  AND collector_name = 'system'
            """, (observation["snapshot_id"],))

    after = fingerprint_window(**options)

    assert before["source_snapshots"] == after["source_snapshots"]

    assert before["source_window_sha256"] != (
        after["source_window_sha256"]
    )


def test_window_provenance_includes_preceding_snapshot(
    candidate_db, incremental_archive, observation
):
    import sqlite3
    from contextlib import closing
    from scripts.window_provenance import fingerprint_window

    _, _, second = incremental_archive

    options = {
        "source": candidate_db,
        "hostname": second["hostname"],
        "start": second["start_utc"],
    }

    before = fingerprint_window(**options)

    assert before["preceding_snapshot_id"] == (
        observation["snapshot_id"]
    )

    with closing(sqlite3.connect(candidate_db)) as conn:
        with conn:
            conn.execute("""
                UPDATE collector_results
                SET data_json = json_set(
                    data_json,
                    '$.interfaces.wlan0.bytes_received',
                    2001
                )
                WHERE snapshot_id = ?
                  AND collector_name = 'network'
            """, (observation["snapshot_id"],))

    after = fingerprint_window(**options)

    assert before["source_window_sha256"] != (
        after["source_window_sha256"]
    )


def test_window_provenance_rejects_missing_collector(
    candidate_db, incremental_archive, observation
):
    import sqlite3
    from contextlib import closing
    from scripts.window_provenance import fingerprint_window

    _, first, _ = incremental_archive

    with closing(sqlite3.connect(candidate_db)) as conn:
        with conn:
            conn.execute("""
                DELETE FROM collector_results
                WHERE snapshot_id = ?
                  AND collector_name = 'network'
            """, (observation["snapshot_id"],))

    with pytest.raises(
        RuntimeError, match="Incomplete source collector records"
    ):
        fingerprint_window(
            source=candidate_db,
            hostname=first["hostname"],
            start=first["start_utc"],
        )


@pytest.fixture
def published_window(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta

    from scripts.aggregate_archive import read_hours
    from scripts.publish_aggregate_window import publish_window

    legacy_archive, first, _ = incremental_archive

    archive = tmp_path / "published.sqlite3"

    options = {
        "source": candidate_db,
        "archive": archive,
        "hostname": first["hostname"],
        "start": first["start_utc"],
        "now": (
            datetime.fromisoformat(first["start_utc"])
            + timedelta(days=2)
        ),
    }

    before = candidate_db.read_bytes()

    result = publish_window(
        initialize=True, **options
    )

    assert result["outcome"] == "initialized"
    assert candidate_db.read_bytes() == before

    payload = read_hours(archive)[0]

    return options, payload, legacy_archive


def test_window_publication_roundtrip(published_window):
    from scripts.aggregate_archive import read_hours
    from scripts.publish_aggregate_window import publish_window

    options, payload, _ = published_window
    archive = options["archive"]

    before = archive.read_bytes()

    result = publish_window(**options)

    assert result["outcome"] == "unchanged"
    assert result["temporary_extract_removed"] is True
    assert result["source_snapshots"] == 1
    assert result["source_window_sha256"] == (
        payload["window_provenance"]["source_window_sha256"]
    )

    assert read_hours(archive) == [payload]
    assert archive.read_bytes() == before

    assert not list(
        archive.parent.glob(".aggregate_window_*")
    )


def test_window_publication_different_physical_digest(
    published_window
):
    from copy import deepcopy
    from scripts.aggregate_archive import append_hour, read_hours

    options, payload, _ = published_window
    archive = options["archive"]

    equivalent = deepcopy(payload)
    equivalent["source_database_sha256"] = "f" * 64

    before = archive.read_bytes()

    assert append_hour(archive, equivalent) == "unchanged"
    assert read_hours(archive) == [payload]
    assert archive.read_bytes() == before


@pytest.mark.parametrize(
    "change", ["source_window", "statistics"]
)
def test_window_publication_conflict(
    published_window, change
):
    from copy import deepcopy
    from scripts.aggregate_archive import append_hour

    options, payload, _ = published_window
    archive = options["archive"]

    conflict = deepcopy(payload)

    if change == "source_window":
        conflict["window_provenance"][
            "source_window_sha256"
        ] = "f" * 64
    else:
        conflict["categories"]["system"]["metrics"][
            "cpu_percent"
        ]["mean"] += 1

    before = archive.read_bytes()

    with pytest.raises(
        RuntimeError, match="Conflicting aggregate"
    ):
        append_hour(archive, conflict)

    assert archive.read_bytes() == before


def test_window_publication_legacy_conflict(published_window):
    from scripts.aggregate_archive import append_hour

    _, payload, legacy_archive = published_window

    before = legacy_archive.read_bytes()

    with pytest.raises(
        RuntimeError, match="Conflicting aggregate"
    ):
        append_hour(legacy_archive, payload)

    assert legacy_archive.read_bytes() == before


def test_window_publication_invalid_provenance(
    published_window
):
    from copy import deepcopy
    from scripts.aggregate_archive import append_hour

    options, payload, _ = published_window

    invalid = deepcopy(payload)
    invalid["window_provenance"]["hostname"] = "wrong-host"

    archive = options["archive"]
    before = archive.read_bytes()

    with pytest.raises(
        ValueError, match="provenance identity mismatch"
    ):
        append_hour(archive, invalid)

    assert archive.read_bytes() == before


def test_window_publication_incomplete_source(
    candidate_db, incremental_archive, tmp_path
):
    from datetime import datetime, timedelta
    from scripts.publish_aggregate_window import publish_window

    _, _, second = incremental_archive

    archive = tmp_path / "unpublished.sqlite3"

    with pytest.raises(
        RuntimeError, match="does not extend through hour end"
    ):
        publish_window(
            source=candidate_db,
            archive=archive,
            hostname=second["hostname"],
            start=second["start_utc"],
            initialize=True,
            now=(
                datetime.fromisoformat(second["start_utc"])
                + timedelta(days=2)
            ),
        )

    assert not archive.exists()

    assert not list(
        tmp_path.glob(".aggregate_window_*")
    )


def test_archive_capacity_low_space(
    incremental_archive, monkeypatch
):
    from types import SimpleNamespace

    from database import archive_capacity
    from scripts.aggregate_archive import append_hour

    archive, _, second = incremental_archive

    before = archive.read_bytes()

    monkeypatch.setattr(
        archive_capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=1024),
    )

    with pytest.raises(
        RuntimeError, match="Insufficient filesystem reserve"
    ):
        append_hour(archive, second)

    assert archive.read_bytes() == before


def test_archive_capacity_daily_low_space(
    complete_daily_archive, monkeypatch
):
    from types import SimpleNamespace

    from database import archive_capacity
    from scripts.archive_daily import persist_day

    archive, hostname, day, now = complete_daily_archive

    before = archive.read_bytes()

    monkeypatch.setattr(
        archive_capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=1024),
    )

    with pytest.raises(
        RuntimeError, match="Insufficient filesystem reserve"
    ):
        persist_day(archive, hostname, day, now=now)

    assert archive.read_bytes() == before


def test_archive_capacity_page_limit(tmp_path, monkeypatch):
    import sqlite3

    from contextlib import closing
    from types import SimpleNamespace
    from database import archive_capacity

    path = tmp_path / "limited.sqlite3"

    monkeypatch.setattr(
        archive_capacity.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=8 * 1024**3),
    )

    with closing(sqlite3.connect(path)) as conn:
        page_size = conn.execute(
            "PRAGMA page_size"
        ).fetchone()[0]

        monkeypatch.setattr(
            archive_capacity,
            "ARCHIVE_MAX_BYTES",
            page_size * 4,
        )

        archive_capacity.enforce_archive_capacity(
            conn, path
        )

        assert conn.execute(
            "PRAGMA max_page_count"
        ).fetchone()[0] == 4

        conn.execute("CREATE TABLE example (data BLOB)")

        with pytest.raises(
            sqlite3.OperationalError, match="full"
        ):
            conn.execute("""
                INSERT INTO example
                VALUES (zeroblob(100000))
            """)


def test_archive_capacity_existing_oversize(
    incremental_archive, monkeypatch
):
    from database import archive_capacity
    from scripts.aggregate_archive import append_hour

    archive, _, second = incremental_archive

    before = archive.read_bytes()

    monkeypatch.setattr(
        archive_capacity,
        "ARCHIVE_MAX_BYTES",
        1,
    )

    with pytest.raises(
        RuntimeError, match="Archive capacity exceeded"
    ):
        append_hour(archive, second)

    assert archive.read_bytes() == before


def test_archive_atomic_initialization_failure(
    published_window, monkeypatch
):
    from scripts import publish_aggregate_window as publisher

    options, _, _ = published_window

    options = dict(options)

    archive = options["archive"].with_name(
        "failed_initialization.sqlite3"
    )

    options["archive"] = archive

    def failed_write(path, payload):
        path.write_bytes(b"incomplete archive")
        raise RuntimeError("Injected initialization failure")

    monkeypatch.setattr(
        publisher, "write_archive", failed_write
    )

    with pytest.raises(
        RuntimeError, match="Injected initialization failure"
    ):
        publisher.publish_window(
            initialize=True, **options
        )

    assert not archive.exists()

    assert not list(
        archive.parent.glob(".aggregate_window_*")
    )


def test_archive_atomic_destination_conflict(
    published_window, monkeypatch
):
    from scripts import publish_aggregate_window as publisher

    options, _, _ = published_window

    options = dict(options)

    archive = options["archive"].with_name(
        "destination_conflict.sqlite3"
    )

    options["archive"] = archive

    original_write = publisher.write_archive

    def competing_write(path, payload):
        original_write(path, payload)

        # Simulate another process creating the destination
        # after our initial existence check.
        archive.write_bytes(b"preserve existing destination")

    monkeypatch.setattr(
        publisher, "write_archive", competing_write
    )

    with pytest.raises(FileExistsError):
        publisher.publish_window(
            initialize=True, **options
        )

    assert archive.read_bytes() == (
        b"preserve existing destination"
    )

    assert not list(
        archive.parent.glob(".aggregate_window_*")
    )


@pytest.fixture
def production_archive_fixture(
    candidate_db, incremental_archive, tmp_path, monkeypatch
):
    from datetime import datetime, timedelta
    from scripts import production_archive as production

    _, first, _ = incremental_archive

    root = tmp_path / "production_archive"

    monkeypatch.setattr(
        production, "SOURCE_DB", candidate_db
    )

    monkeypatch.setattr(
        production, "ARCHIVE_ROOT", root
    )

    monkeypatch.setattr(
        production, "HOSTNAME", first["hostname"]
    )

    start = datetime.fromisoformat(first["start_utc"])

    options = {
        "start": start.isoformat(),
        "now": start + timedelta(days=2),
    }

    return production, root, options


def test_production_archive_initialize(
    production_archive_fixture, candidate_db
):
    production, root, options = production_archive_fixture

    before = candidate_db.read_bytes()

    result = production.publish_production_hour(
        initialize=True, **options
    )

    archive = root / "aggregates.sqlite3"

    assert result["outcome"] == "initialized"
    assert result["verified_hours"] == 1
    assert result["archived_snapshots"] == 1
    assert result["raw_data_deleted"] is False

    assert archive.stat().st_mode & 0o777 == 0o600
    assert root.stat().st_mode & 0o777 == 0o700

    assert candidate_db.read_bytes() == before


def test_production_archive_explicit_initialization(
    production_archive_fixture
):
    production, root, options = production_archive_fixture

    with pytest.raises(
        RuntimeError, match="explicit initialization"
    ):
        production.publish_production_hour(**options)

    assert not (root / "aggregates.sqlite3").exists()


def test_production_archive_retry(
    production_archive_fixture
):
    production, root, options = production_archive_fixture

    production.publish_production_hour(
        initialize=True, **options
    )

    archive = root / "aggregates.sqlite3"
    before = archive.read_bytes()

    result = production.publish_production_hour(**options)

    assert result["outcome"] == "unchanged"
    assert result["verified_hours"] == 1
    assert archive.read_bytes() == before

    with pytest.raises(FileExistsError):
        production.publish_production_hour(
            initialize=True, **options
        )

    assert archive.read_bytes() == before


def test_production_archive_grace_period(
    production_archive_fixture
):
    from datetime import datetime, timedelta

    production, root, options = production_archive_fixture

    options = dict(options)

    options["now"] = (
        datetime.fromisoformat(options["start"])
        + timedelta(hours=1, minutes=2)
    )

    with pytest.raises(
        RuntimeError, match="grace period"
    ):
        production.publish_production_hour(
            initialize=True, **options
        )

    assert not (root / "aggregates.sqlite3").exists()


def test_production_archive_rejects_sequence_gap(
    production_archive_fixture
):
    from datetime import datetime, timedelta

    production, root, options = production_archive_fixture

    production.publish_production_hour(
        initialize=True, **options
    )

    archive = root / "aggregates.sqlite3"
    before = archive.read_bytes()

    options = dict(options)

    options["start"] = (
        datetime.fromisoformat(options["start"])
        + timedelta(hours=2)
    ).isoformat()

    with pytest.raises(
        RuntimeError, match="break archive sequence"
    ):
        production.publish_production_hour(**options)

    assert archive.read_bytes() == before


def test_production_archive_unresolved_staging(
    production_archive_fixture
):
    production, root, options = production_archive_fixture

    root.mkdir(mode=0o700)

    orphan = root / ".aggregate_window_interrupted"
    orphan.mkdir(mode=0o700)

    with pytest.raises(
        RuntimeError, match="Unresolved archive staging"
    ):
        production.publish_production_hour(
            initialize=True, **options
        )

    assert orphan.exists()
    assert not (root / "aggregates.sqlite3").exists()


def test_production_archive_lock_contention(
    production_archive_fixture
):
    from scripts.maintenance_lock import maintenance_lock

    production, root, options = production_archive_fixture

    with maintenance_lock(root):
        with pytest.raises(RuntimeError):
            production.publish_production_hour(
                initialize=True, **options
            )

    assert not (root / "aggregates.sqlite3").exists()


@pytest.fixture
def aggregate_backup_fixture(
    production_archive_fixture, tmp_path
):
    production, root, options = production_archive_fixture

    production.publish_production_hour(
        initialize=True, **options
    )

    return root, tmp_path / "archive_backups"


def test_aggregate_backup_roundtrip(
    aggregate_backup_fixture
):
    from pathlib import Path

    from scripts.backup_aggregate_archive import (
        create_archive_backup,
        verify_archive_backup,
    )

    root, backups = aggregate_backup_fixture

    source = root / "aggregates.sqlite3"
    before = source.read_bytes()

    report = create_archive_backup(
        archive_root=root,
        backup_root=backups,
    )

    bundle = Path(report["backup_directory"])

    assert report["status"] == "verified"
    assert report["inspection"]["verified_hours"] == 1
    assert report["inspection"]["verified_days"] == 0
    assert report["inspection"]["archived_snapshots"] == 1

    assert verify_archive_backup(bundle) == report

    assert (bundle / "aggregates.sqlite3").read_bytes() == before
    assert source.read_bytes() == before

    assert bundle.stat().st_mode & 0o777 == 0o700


def test_aggregate_backup_restore(
    aggregate_backup_fixture, tmp_path
):
    import shutil
    from pathlib import Path

    from scripts.aggregate_archive import read_hours
    from scripts.backup_aggregate_archive import (
        create_archive_backup,
        inspect_archive_file,
    )

    root, backups = aggregate_backup_fixture

    report = create_archive_backup(
        archive_root=root,
        backup_root=backups,
    )

    copied = (
        Path(report["backup_directory"])
        / "aggregates.sqlite3"
    )

    restored = tmp_path / "restored_aggregates.sqlite3"

    shutil.copyfile(copied, restored)

    assert inspect_archive_file(restored) == (
        report["inspection"]
    )

    assert read_hours(restored) == read_hours(
        root / "aggregates.sqlite3"
    )


def test_aggregate_backup_detects_corruption(
    aggregate_backup_fixture
):
    from pathlib import Path

    from scripts.backup_aggregate_archive import (
        create_archive_backup,
        verify_archive_backup,
    )

    root, backups = aggregate_backup_fixture

    report = create_archive_backup(
        archive_root=root,
        backup_root=backups,
    )

    bundle = Path(report["backup_directory"])

    with (bundle / "aggregates.sqlite3").open("ab") as handle:
        handle.write(b"intentional corruption")

    with pytest.raises(
        RuntimeError, match="checksum mismatch"
    ):
        verify_archive_backup(bundle)


def test_aggregate_backup_lock_contention(
    aggregate_backup_fixture
):
    from scripts.backup_aggregate_archive import (
        create_archive_backup,
    )
    from scripts.maintenance_lock import maintenance_lock

    root, backups = aggregate_backup_fixture

    with maintenance_lock(root):
        with pytest.raises(RuntimeError):
            create_archive_backup(
                archive_root=root,
                backup_root=backups,
            )

    assert not backups.exists()


def test_aggregate_backup_failure_cleanup(
    aggregate_backup_fixture, monkeypatch
):
    from scripts import backup_aggregate_archive as backup

    root, backups = aggregate_backup_fixture

    source = root / "aggregates.sqlite3"
    before = source.read_bytes()

    def fail_verification(path):
        raise RuntimeError("Injected verification failure")

    monkeypatch.setattr(
        backup,
        "inspect_archive_file",
        fail_verification,
    )

    with pytest.raises(
        RuntimeError, match="Injected verification failure"
    ):
        backup.create_archive_backup(
            archive_root=root,
            backup_root=backups,
        )

    assert not list(backups.glob(".pending_*"))
    assert not list(backups.glob("aggregates_*"))
    assert source.read_bytes() == before


@pytest.fixture
def daily_backup_fixture(
    candidate_db, complete_daily_archive,
    tmp_path, monkeypatch
):
    from scripts import production_archive
    from scripts.aggregate_archive import (
        read_hours,
        append_hour,
    )
    from scripts.rehearse_aggregate_archive import write_archive
    from scripts.window_provenance import fingerprint_window
    from scripts.archive_daily import persist_day

    original, hostname, day, now = complete_daily_archive

    monkeypatch.setattr(
        production_archive, "HOSTNAME", hostname
    )

    root = tmp_path / "daily_backup_source"
    root.mkdir(mode=0o700)

    archive = root / "aggregates.sqlite3"

    for index, payload in enumerate(read_hours(original)):
        payload["window_provenance"] = fingerprint_window(
            source=candidate_db,
            hostname=hostname,
            start=payload["start_utc"],
        )

        if index == 0:
            write_archive(archive, payload)
        else:
            append_hour(archive, payload)

    persist_day(archive, hostname, day, now=now)

    return root, tmp_path / "daily_backups", hostname, day, now


def test_aggregate_backup_daily_roundtrip(
    daily_backup_fixture
):
    from pathlib import Path

    from scripts.backup_aggregate_archive import (
        create_archive_backup,
        verify_archive_backup,
    )
    from scripts.archive_daily import read_day

    root, backups, hostname, day, now = daily_backup_fixture

    result = create_archive_backup(
        archive_root=root,
        backup_root=backups,
    )

    assert result["inspection"]["verified_hours"] == 24
    assert result["inspection"]["verified_days"] == 1
    assert result["inspection"]["archived_snapshots"] == 2

    bundle = Path(result["backup_directory"])

    assert verify_archive_backup(bundle) == result

    assert read_day(
        bundle / "aggregates.sqlite3",
        hostname, day, now=now,
    ) == read_day(
        root / "aggregates.sqlite3",
        hostname, day, now=now,
    )


def test_aggregate_backup_rejects_inconsistent_daily(
    daily_backup_fixture
):
    import sqlite3
    from contextlib import closing

    from scripts.backup_aggregate_archive import (
        create_archive_backup,
    )
    from scripts.rehearse_aggregate_archive import (
        payload_checksum,
    )

    root, backups, _, _, _ = daily_backup_fixture

    archive = root / "aggregates.sqlite3"

    with closing(sqlite3.connect(archive)) as conn:
        with conn:
            conn.execute("""
                UPDATE daily_aggregates
                SET payload_json = ?,
                    payload_sha256 = ?
            """, ("{}", payload_checksum("{}")))

    before = archive.read_bytes()

    with pytest.raises(
        RuntimeError,
        match="Daily aggregate differs from source hours",
    ):
        create_archive_backup(
            archive_root=root,
            backup_root=backups,
        )

    assert archive.read_bytes() == before
    assert not list(backups.glob("aggregates_*"))
    assert not list(backups.glob(".pending_*"))


def test_archive_catchup_bounded_plan():
    from datetime import datetime, timedelta, UTC
    from scripts.archive_catchup import plan_hours

    start = datetime(2026, 12, 16, tzinfo=UTC)
    latest = start + timedelta(hours=10)
    now = latest + timedelta(minutes=10)

    pending, selected = plan_hours(
        start, latest, now, 6
    )

    assert pending == 10
    assert len(selected) == 6
    assert selected[0] == start.isoformat()
    assert selected[-1] == (
        start + timedelta(hours=5)
    ).isoformat()


def test_archive_catchup_grace_and_watermark():
    from datetime import datetime, timedelta, UTC
    from scripts.archive_catchup import plan_hours

    start = datetime(2026, 12, 16, tzinfo=UTC)
    end = start + timedelta(hours=1)

    assert plan_hours(
        start, end,
        end + timedelta(minutes=4),
        6,
    ) == (0, [])

    assert plan_hours(
        start,
        end - timedelta(seconds=1),
        end + timedelta(minutes=10),
        6,
    ) == (0, [])

    assert plan_hours(
        start, end,
        end + timedelta(minutes=5),
        6,
    ) == (1, [start.isoformat()])


def test_archive_catchup_daily_boundaries():
    from datetime import datetime, timedelta, UTC
    from scripts.archive_catchup import plan_days

    first = datetime(2026, 12, 15, 19, tzinfo=UTC)
    last = datetime(2026, 12, 19, 3, tzinfo=UTC)

    assert plan_days(
        first, last, set(), last, 2
    ) == ["2026-12-16", "2026-12-17"]

    assert plan_days(
        first, last,
        {"2026-12-16", "2026-12-17"},
        last,
        2,
    ) == ["2026-12-18"]

    assert plan_days(
        first,
        first + timedelta(hours=4),
        set(),
        last,
        2,
    ) == []


def test_archive_catchup_no_implicit_initialization(
    production_archive_fixture
):
    from scripts.archive_catchup import run_catchup

    _, root, options = production_archive_fixture

    with pytest.raises(
        RuntimeError, match="explicit initialization"
    ):
        run_catchup(
            apply=True,
            now=options["now"],
        )

    assert not (root / "aggregates.sqlite3").exists()


def test_archive_catchup_hourly_publication(
    production_archive_fixture, candidate_db, observation
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from scripts.archive_catchup import run_catchup
    from scripts.aggregate_archive import read_hours

    production, root, options = production_archive_fixture

    production.publish_production_hour(
        initialize=True, **options
    )

    third = deepcopy(observation)
    third["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        third[key] = (
            datetime.fromisoformat(third[key])
            + timedelta(hours=2)
        ).isoformat()

    for collector in third["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(hours=2)
        ).isoformat()

    storage.store_snapshot(third, candidate_db)

    archive = root / "aggregates.sqlite3"

    before = archive.read_bytes()
    source_before = candidate_db.read_bytes()

    dry = run_catchup(now=options["now"])

    assert dry["mode"] == "DRY_RUN"
    assert dry["initial_hourly_backlog"] == 1
    assert len(dry["planned_hours"]) == 1
    assert dry["hourly_publications"] == 0
    assert archive.read_bytes() == before

    applied = run_catchup(
        apply=True, now=options["now"]
    )

    assert applied["hourly_publications"] == 1
    assert applied["hourly_results"][0]["outcome"] == "inserted"
    assert len(read_hours(archive)) == 2

    published = archive.read_bytes()

    repeated = run_catchup(
        apply=True, now=options["now"]
    )

    assert repeated["hourly_publications"] == 0
    assert archive.read_bytes() == published
    assert candidate_db.read_bytes() == source_before


def test_archive_catchup_daily_publication(
    daily_backup_fixture, candidate_db,
    observation, monkeypatch
):
    import sqlite3

    from contextlib import closing
    from copy import deepcopy
    from datetime import datetime, timedelta, UTC
    from uuid import uuid4

    from scripts import production_archive as production
    from scripts.archive_catchup import run_catchup
    from scripts.archive_daily import read_day

    root, _, hostname, day, now = daily_backup_fixture

    monkeypatch.setattr(
        production, "ARCHIVE_ROOT", root
    )

    monkeypatch.setattr(
        production, "SOURCE_DB", candidate_db
    )

    archive = root / "aggregates.sqlite3"

    # Remove only the synthetic daily record in this test.
    with closing(sqlite3.connect(archive)) as conn:
        with conn:
            conn.execute("DELETE FROM daily_aggregates")

    watermark = (
        datetime.fromisoformat(day).replace(tzinfo=UTC)
        + timedelta(days=1)
    )

    later = deepcopy(observation)
    later["snapshot_id"] = str(uuid4())

    delta = watermark - datetime.fromisoformat(
        observation["started_at_utc"]
    )

    for key in ("started_at_utc", "completed_at_utc"):
        later[key] = (
            datetime.fromisoformat(later[key]) + delta
        ).isoformat()

    for collector in later["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + delta
        ).isoformat()

    storage.store_snapshot(later, candidate_db)

    before = archive.read_bytes()

    dry = run_catchup(now=now)

    assert dry["planned_days"] == [day]
    assert archive.read_bytes() == before

    applied = run_catchup(apply=True, now=now)

    assert applied["hourly_publications"] == 0
    assert applied["daily_publications"] == 1
    assert applied["daily_results"][0]["outcome"] == "inserted"

    payload = read_day(
        archive, hostname, day, now=now
    )

    assert payload["archived_hours"] == 24
    assert payload["source_snapshots"] == 2

    published = archive.read_bytes()

    repeated = run_catchup(apply=True, now=now)

    assert repeated["daily_publications"] == 0
    assert archive.read_bytes() == published

def test_baseline_sample_weighting(
    candidate_db, incremental_archive, observation
):
    from copy import deepcopy
    from datetime import datetime, timedelta
    from uuid import uuid4

    from analytics.baselines import build_baseline
    from scripts.rehearse_aggregate_archive import build_hour

    _, first, second = incremental_archive

    extra = deepcopy(observation)
    extra["snapshot_id"] = str(uuid4())

    for key in ("started_at_utc", "completed_at_utc"):
        extra[key] = (
            datetime.fromisoformat(extra[key])
            + timedelta(seconds=30)
        ).isoformat()

    for collector in extra["collectors"].values():
        data = collector["data"]

        data["timestamp_utc"] = (
            datetime.fromisoformat(data["timestamp_utc"])
            + timedelta(seconds=30)
        ).isoformat()

    extra["collectors"]["system"]["data"]["cpu_percent"] = 45.0

    storage.store_snapshot(extra, candidate_db)

    start = datetime.fromisoformat(first["start_utc"])
    now = start + timedelta(days=2)

    hours = [
        build_hour(
            candidate_db,
            first["hostname"],
            payload["start_utc"],
            now=now,
        )
        for payload in (first, second)
    ]

    result = build_baseline(
        hours,
        hostname=first["hostname"],
        min_hours=2,
        min_samples=1,
    )

    cpu = result["metrics"]["cpu_percent"]

    assert result["source_snapshots"] == 3
    assert cpu["count"] == 3
    assert cpu["mean"] == pytest.approx(25.0)
    assert cpu["minimum"] == 15.0
    assert cpu["maximum"] == 45.0
    assert cpu["qualifying_hours"] == 2
    assert cpu["status"] == "ready"


def test_baseline_provisional_history(incremental_archive):
    from analytics.baselines import build_baseline

    _, first, second = incremental_archive

    result = build_baseline(
        [first, second],
        hostname=first["hostname"],
    )

    assert result["archived_hours"] == 2
    assert result["source_snapshots"] == 2
    assert result["ready_metrics"] == 0
    assert len(result["metrics"]) == 14

    assert result["metrics"]["cpu_percent"][
        "status"
    ] == "provisional"


def test_baseline_historical_cutoff(incremental_archive):
    from analytics.baselines import build_baseline

    _, first, second = incremental_archive

    result = build_baseline(
        [first, second],
        hostname=first["hostname"],
        end=first["end_utc"],
    )

    assert result["archived_hours"] == 1
    assert result["source_snapshots"] == 1
    assert result["actual_end_utc"] == first["end_utc"]

    assert result["metrics"]["cpu_percent"]["count"] == 1


def test_baseline_sparse_day(complete_daily_archive):
    from analytics.baselines import build_baseline
    from scripts.aggregate_archive import read_hours

    archive, hostname, _, _ = complete_daily_archive

    result = build_baseline(
        read_hours(archive),
        hostname=hostname,
    )

    cpu = result["metrics"]["cpu_percent"]

    assert result["archived_hours"] == 24
    assert result["source_snapshots"] == 2
    assert cpu["hours_with_measurements"] == 2
    assert cpu["qualifying_hours"] == 0
    assert cpu["status"] == "provisional"


def test_baseline_empty_window(incremental_archive):
    from analytics.baselines import build_baseline

    _, first, second = incremental_archive

    with pytest.raises(
        RuntimeError, match="No archived hours"
    ):
        build_baseline(
            [first, second],
            hostname=first["hostname"],
            end=first["start_utc"],
        )
