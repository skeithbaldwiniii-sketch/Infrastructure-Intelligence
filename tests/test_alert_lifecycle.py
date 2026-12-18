"""Regression tests for availability alert lifecycle replay."""

from datetime import datetime, timedelta, UTC

import pytest

from analytics.connectivity import PROBES
from analytics.alert_lifecycle import replay_alerts


def record(minute, status="ok"):
    data = {
        name: {
            "status": "ok",
            field: 5,
        }
        for name, (field, _) in PROBES.items()
    }

    data["external_dns"]["status"] = status

    return {
        "hostname": "test-host",
        "started_at_utc": (
            datetime(2026, 12, 16, tzinfo=UTC)
            + timedelta(minutes=minute)
        ).isoformat(),
        "collector_status": "collected",
        "data": data,
    }


def replay(*statuses):
    return replay_alerts([
        record(i, status)
        for i, status in enumerate(statuses)
    ])


def dns_state(result):
    return result["probe_states"]["external_dns"]


def test_alert_normal():
    result = replay("ok", "ok", "ok")
    assert result["alerts_opened"] == 0
    assert dns_state(result)["state"] == "normal"


def test_alert_isolated_failure():
    result = replay("failed", "ok")
    assert result["alerts_opened"] == 0
    assert dns_state(result)["state"] == "normal"


def test_alert_pending():
    result = replay("failed", "failed")
    assert result["alerts_opened"] == 0
    assert dns_state(result)["state"] == "pending"


def test_alert_opens_once():
    result = replay(*(["failed"] * 8))
    assert result["alerts_opened"] == 1
    assert result["unresolved_alerts"] == 1
    assert result["notifications_sent"] == 0


def test_alert_confirmed_recovery():
    result = replay(
        "failed", "failed", "failed", "ok", "ok"
    )

    assert result["alerts_opened"] == 1
    assert result["alerts_recovered"] == 1
    assert result["unresolved_alerts"] == 0
    assert dns_state(result)["state"] == "normal"


def test_alert_recovery_interrupted():
    result = replay(
        "failed", "failed", "failed",
        "ok", "failed", "ok"
    )

    assert result["alerts_opened"] == 1
    assert result["alerts_recovered"] == 0
    assert dns_state(result)["state"] == "recovering"


def test_alert_unknown_does_not_resolve():
    result = replay(
        "failed", "failed", "failed",
        "ok", "unknown", "ok"
    )

    assert result["alerts_recovered"] == 0
    assert result["unresolved_alerts"] == 1
    assert dns_state(result)["state"] == "recovering"


def test_alert_unknown_breaks_pending():
    result = replay(
        "failed", "failed", "unknown", "failed"
    )

    assert result["alerts_opened"] == 0
    assert dns_state(result)["consecutive_failures"] == 1


def test_alert_gap_breaks_pending():
    result = replay_alerts([
        record(0, "failed"),
        record(1, "failed"),
        record(4, "failed"),
    ])

    assert result["collection_gaps"] == 1
    assert result["alerts_opened"] == 0


def test_alert_gap_does_not_resolve():
    result = replay_alerts([
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
        record(3, "ok"),
        record(6, "ok"),
    ])

    assert result["collection_gaps"] == 1
    assert result["alerts_recovered"] == 0
    assert result["unresolved_alerts"] == 1


def test_alert_reopens_after_recovery():
    result = replay(
        "failed", "failed", "failed",
        "ok", "ok",
        "failed", "failed", "failed",
    )

    assert result["alerts_opened"] == 2
    assert result["alerts_recovered"] == 1
    assert result["unresolved_alerts"] == 1


def test_alert_empty_history():
    result = replay_alerts([])

    assert result["source_snapshots"] == 0
    assert result["alerts_opened"] == 0

    for state in result["probe_states"].values():
        assert state["last_outcome"] == "unknown"


def test_alert_rejects_unordered_observations():
    with pytest.raises(ValueError, match="chronological"):
        replay_alerts([record(1), record(0)])


def test_alert_resume_matches_full_replay():
    from copy import deepcopy

    records = [
        record(0, "failed"),
        record(1, "failed"),
        record(2, "failed"),
        record(3, "ok"),
        record(4, "unknown"),
        record(5, "ok"),
        record(8, "ok"),
        record(9, "ok"),
        record(10, "failed"),
        record(11, "failed"),
        record(12, "failed"),
        record(13, "failed"),
        record(14, "ok"),
        record(15, "ok"),
        record(16, "failed"),
        record(17, "failed"),
    ]

    full = replay_alerts(records)

    assert full["alerts_opened"] == 2
    assert full["alerts_recovered"] == 2

    for split in range(len(records) + 1):
        first = replay_alerts(records[:split])
        preserved = deepcopy(first)

        second = replay_alerts(
            records[split:],
            resume_from=first,
        )

        assert first == preserved
        assert second["probe_states"] == full["probe_states"]
        assert second["unresolved_alerts"] == full["unresolved_alerts"]
        assert second["last_processed_utc"] == full["last_processed_utc"]
        assert first["events"] + second["events"] == full["events"]

        for field in (
            "source_snapshots",
            "alerts_opened",
            "alerts_recovered",
            "collection_gaps",
        ):
            assert first[field] + second[field] == full[field]


def test_alert_resume_empty_batch():
    first = replay("failed", "failed", "failed")

    second = replay_alerts([], resume_from=first)

    assert second["source_snapshots"] == 0
    assert second["alerts_opened"] == 0
    assert second["unresolved_alerts"] == 1
    assert second["probe_states"] == first["probe_states"]


def test_alert_resume_rejects_overlap():
    first = replay("failed", "failed")

    with pytest.raises(ValueError, match="chronological"):
        replay_alerts(
            [record(1, "failed")],
            resume_from=first,
        )


def test_alert_resume_rejects_other_host():
    first = replay("failed", "failed")
    next_record = record(2, "failed")
    next_record["hostname"] = "different-host"

    with pytest.raises(ValueError, match="Mixed hostnames"):
        replay_alerts(
            [next_record],
            resume_from=first,
        )


def test_alert_duplicate_minute_rejected():
    first = record(0, "failed")
    second = record(0, "failed")

    second["started_at_utc"] = (
        datetime.fromisoformat(first["started_at_utc"])
        + timedelta(seconds=20)
    ).isoformat()

    with pytest.raises(ValueError, match="Duplicate observation minute"):
        replay_alerts([first, second])


def test_alert_resume_duplicate_minute_rejected():
    first = replay("failed")
    second = record(0, "failed")

    second["started_at_utc"] = (
        datetime.fromisoformat(second["started_at_utc"])
        + timedelta(seconds=20)
    ).isoformat()

    with pytest.raises(ValueError, match="Duplicate observation minute"):
        replay_alerts([second], resume_from=first)


def test_alert_resume_incompatible_policy():
    first = replay("failed")
    first["policy"]["failures_to_open"] = 1

    with pytest.raises(ValueError, match="Incompatible"):
        replay_alerts(
            [record(1, "failed")],
            resume_from=first,
        )
