"""Incident dashboard regression tests."""

from datetime import datetime, timedelta, UTC

import pytest

from scripts import dashboard_incidents as incidents


NOW = datetime(2026, 12, 17, 1, 2, tzinfo=UTC)


def test_incident_history_invalid_range():
    with pytest.raises(ValueError, match="Unsupported"):
        incidents.collect_incidents(hours=1000, now=NOW)


def test_incident_history_truncated_source(monkeypatch):
    monkeypatch.setattr(
        incidents,
        "query_history",
        lambda *args, **kwargs: {
            "records": [],
            "truncated": True,
        },
    )

    with pytest.raises(RuntimeError, match="Incomplete"):
        incidents.collect_incidents(now=NOW)


def test_incident_context_exact_identity(monkeypatch):
    timestamp = (
        NOW - timedelta(minutes=10)
    ).isoformat()

    record = {
        "snapshot_id": "snapshot-1",
        "started_at_utc": timestamp,
        "collector_status": "collected",
        "data": {
            "local_dns": {
                "status": "ok",
                "query_time_ms": 983,
            },
            "external_dns": {
                "status": "failed",
                "query_time_ms": 0,
            },
        },
    }

    monkeypatch.setattr(
        incidents,
        "query_history",
        lambda *args, **kwargs: {
            "records": [record],
            "truncated": False,
        },
    )

    monkeypatch.setattr(
        incidents,
        "analyze_context",
        lambda *args, **kwargs: {
            "groups": [{
                "context": [{
                    "snapshot_id": "snapshot-1",
                    "started_at_utc": timestamp,
                }],
            }],
        },
    )

    result = incidents.collect_incidents(now=NOW)

    measurements = (
        result["groups"][0]["context"][0]
        ["network_measurements"]
    )

    assert measurements["local_dns"]["latency_ms"] == 983
    assert measurements["external_dns"]["outcome"] == "failed"
    assert measurements["external_dns"]["latency_ms"] is None

    record["snapshot_id"] = "different-snapshot"

    with pytest.raises(KeyError):
        incidents.collect_incidents(now=NOW)


def test_incident_html_escaping():
    result = incidents.table(
        ("Probe",),
        [("<script>alert(1)</script>",)],
    )

    assert "<script>" not in result
    assert "&lt;script&gt;" in result


def test_incident_missing_measurement():
    assert incidents.number(None, " ms") == "Unavailable"
    assert incidents.number(0, " ms") == "0.00 ms"


def test_incident_empty_history_rendering():
    report = {
        "hostname": "test-host",
        "hours": 24,
        "start_utc": "2026-12-16T00:00:00+00:00",
        "end_utc": "2026-12-17T00:00:00+00:00",
        "aligned_snapshots": 0,
        "expected_minutes": 1440,
        "incident_groups": 0,
        "groups_displayed": 0,
        "groups": [],
        "groups_by_priority": {
            priority: 0
            for priority in incidents.PRIORITIES
        },
        "affected": {
            "snapshots": 0,
            "metrics": {},
        },
        "unaffected": {
            "snapshots": 0,
            "metrics": {},
        },
    }

    page = incidents.render_incidents(report)

    assert "No observations available" in page
    assert "Incident investigation" in page
    assert "not evidence of causation" in page
