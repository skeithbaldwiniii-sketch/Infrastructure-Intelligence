"""Read-only availability alert lifecycle simulation."""

import socket
import argparse
import json

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta

from analytics.connectivity import PROBES
from analytics.history import query_history


FAILURES_TO_OPEN = 3
SUCCESSES_TO_RECOVER = 2
MAX_GAP_SECONDS = 90


def probe_outcome(record, name):
    if record.get("collector_status") != "collected":
        return "unknown"

    data = record.get("data")

    if not isinstance(data, dict):
        return "unknown"

    probe = data.get(name)

    if not isinstance(probe, dict):
        return "unknown"

    status = probe.get("status")

    if status == "ok":
        return "success"

    if status == "failed":
        return "failure"

    return "unknown"


def initial_state():
    return {
        "state": "normal",
        "consecutive_failures": 0,
        "consecutive_successes": 0,
        "first_failure_utc": None,
        "opened_at_utc": None,
        "last_outcome": "unknown",
        "last_observed_utc": None,
        "unknown_observations": 0,
        "interrupted_sequences": 0,
    }


def interrupt_sequence(state):
    state["consecutive_failures"] = 0
    state["consecutive_successes"] = 0
    state["interrupted_sequences"] += 1

    if state["opened_at_utc"] is not None:
        state["state"] = "open"
    else:
        state["state"] = "normal"
        state["first_failure_utc"] = None


def replay_alerts(
    records,
    *,
    max_events=20,
    resume_from=None,
):
    if type(max_events) is not int or max_events < 0:
        raise ValueError("Invalid event limit")

    states = {
        name: initial_state()
        for name in PROBES
    }

    events = []
    counts = Counter()
    previous = None
    hostname = None
    gaps = 0
    total = 0

    policy = {
        "failures_to_open": FAILURES_TO_OPEN,
        "successes_to_recover": SUCCESSES_TO_RECOVER,
        "maximum_gap_seconds": MAX_GAP_SECONDS,
    }

    if resume_from is not None:
        if (
            resume_from.get("alert_lifecycle_version") != 1
            or resume_from.get("policy") != policy
            or resume_from.get("mode")
            != "historical_shadow_replay"
        ):
            raise ValueError("Incompatible replay checkpoint")

        hostname = resume_from["replay_hostname"]
        cursor = resume_from["last_processed_utc"]

        states = deepcopy(resume_from["probe_states"])

        if set(states) != set(PROBES):
            raise ValueError("Checkpoint probe mismatch")

        if cursor is not None:
            previous = datetime.fromisoformat(cursor)

            if previous.utcoffset() != timedelta(0):
                raise ValueError("Checkpoint timestamp must be UTC")

            if not isinstance(hostname, str) or not hostname:
                raise ValueError("Invalid checkpoint hostname")

        elif hostname is not None:
            raise ValueError("Invalid empty checkpoint")

        for state in states.values():
            if set(state) != set(initial_state()):
                raise ValueError("Checkpoint state mismatch")

            if state["last_observed_utc"] != cursor:
                raise ValueError("Checkpoint cursor mismatch")

    def emit(name, event_type, timestamp, state):
        counts[event_type] += 1

        if len(events) < max_events:
            events.append({
                "probe": name,
                "event_type": event_type,
                "observed_at_utc": timestamp,
                "first_failure_utc": (
                    state["first_failure_utc"]
                ),
                "opened_at_utc": state["opened_at_utc"],
            })

    for record in records:
        timestamp = datetime.fromisoformat(
            record["started_at_utc"]
        )

        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("Observation timestamp must be UTC")

        current_host = record["hostname"]

        if not isinstance(current_host, str) or not current_host:
            raise ValueError("Invalid observation hostname")

        if hostname is None:
            hostname = current_host
        elif hostname != current_host:
            raise ValueError("Mixed hostnames")

        if previous is not None:
            elapsed = (timestamp - previous).total_seconds()

            if elapsed <= 0:
                raise ValueError(
                    "Observations must be chronological"
                )

            if (
                timestamp.replace(second=0, microsecond=0)
                == previous.replace(second=0, microsecond=0)
            ):
                raise ValueError("Duplicate observation minute")

            if elapsed > MAX_GAP_SECONDS:
                gaps += 1

                for state in states.values():
                    interrupt_sequence(state)

        previous = timestamp
        total += 1
        observed_at = timestamp.isoformat()

        for name, state in states.items():
            outcome = probe_outcome(record, name)

            state["last_outcome"] = outcome
            state["last_observed_utc"] = observed_at

            if outcome == "unknown":
                state["unknown_observations"] += 1
                interrupt_sequence(state)
                continue

            if outcome == "failure":
                state["consecutive_successes"] = 0

                if state["opened_at_utc"] is not None:
                    state["state"] = "open"
                    state["consecutive_failures"] += 1
                    continue

                if state["consecutive_failures"] == 0:
                    state["first_failure_utc"] = observed_at

                state["consecutive_failures"] += 1
                state["state"] = "pending"

                if (
                    state["consecutive_failures"]
                    >= FAILURES_TO_OPEN
                ):
                    state["state"] = "open"
                    state["opened_at_utc"] = observed_at

                    emit(
                        name, "opened", observed_at, state
                    )

                continue

            state["consecutive_failures"] = 0

            if state["opened_at_utc"] is not None:
                state["consecutive_successes"] += 1
                state["state"] = "recovering"

                if (
                    state["consecutive_successes"]
                    >= SUCCESSES_TO_RECOVER
                ):
                    emit(
                        name, "recovered", observed_at, state
                    )

                    state["state"] = "normal"
                    state["opened_at_utc"] = None
                    state["first_failure_utc"] = None
                    state["consecutive_successes"] = 0

            else:
                state["state"] = "normal"
                state["first_failure_utc"] = None
                state["consecutive_successes"] = 0

    return {
        "alert_lifecycle_version": 1,
        "mode": "historical_shadow_replay",
        "source_snapshots": total,
        "collection_gaps": gaps,
        "policy": policy,
        "replay_hostname": hostname,
        "last_processed_utc": (
            previous.isoformat()
            if previous is not None else None
        ),
        "resumed": resume_from is not None,
        "alerts_opened": counts["opened"],
        "alerts_recovered": counts["recovered"],
        "unresolved_alerts": sum(
            state["opened_at_utc"] is not None
            for state in states.values()
        ),
        "probe_states": states,
        "events_displayed": len(events),
        "events": events,
        "notifications_sent": 0,
    }


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--hostname", default=socket.gethostname())
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--limit", type=int, default=10000)

    args = parser.parse_args()

    history = query_history(
        "network",
        hostname=args.hostname,
        start=args.start,
        end=args.end,
        limit=args.limit,
    )

    if history["truncated"]:
        raise RuntimeError("Incomplete alert replay history")

    result = replay_alerts(history["records"])

    result.update({
        "hostname": args.hostname,
        "start_utc": args.start,
        "end_utc": args.end,
    })

    print(json.dumps(result, indent=4, allow_nan=False))


if __name__ == "__main__":
    main()
