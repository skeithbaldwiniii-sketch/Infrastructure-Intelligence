# Validation Report

## 1. Validation scope

This report records the production validation checkpoint
completed on December 16, 2026.

Application source checkpoint: 1c2b4b8.

The results describe a specific deployment and are
not universal performance guarantees.

## 2. Validated environment

| Component | Environment |
| --- | --- |
| Hardware | Raspberry Pi 4 |
| Architecture | ARM64 |
| Operating system | Debian Linux |
| Installed memory | 4 GB |
| Python | 3.13.5 |
| Runtime dependency | psutil 7.2.2 |
| Testing dependency | pytest 9.2.0 |
| Database engine | SQLite |
| Service manager | systemd |
| Startup mode | Headless multi-user target |

Existing DNS and hockey scoreboard services remained
part of the monitored production environment.

## 3. Automated regression testing

Final application regression results:

| Metric | Result |
| --- | --- |
| Tests passed | 534 |
| Tests failed | 0 |
| Reported warnings | 0 |
| Recorded execution duration | 26.02 seconds |
| Application development commits | 76 |

The regression suite covers telemetry collection,
measurement validation, database persistence, migration,
historical analytics, aggregation, alert lifecycle state,
backup maintenance, dashboard behavior, and HTTP
concurrency safeguards.

A passing regression suite does not establish complete
code coverage or absence of undiscovered defects.

## 4. Production database validation

All three production databases passed SQLite integrity
and foreign key checks following a controlled reboot.

| Database | Integrity | Foreign key violations |
| --- | --- | --- |
| Raw telemetry | Pass | 0 |
| Historical aggregates | Pass | 0 |
| Persistent alerts | Pass | 0 |

Recorded post-reboot data inventory:

| Metric | Count |
| --- | --- |
| Telemetry snapshots | 1554 |
| Collector results | 4662 |
| Legacy system observations | 5 |
| Hourly aggregates | 26 |
| Daily aggregates | 1 |
| Verified alert source hours | 26 |
| Persistent alert events | 0 |

Combined database size was approximately 16.03 MiB.

## 5. Backup and recovery validation

Validation exercises included:

- Verified online SQLite backup creation.
- Isolated database restoration.
- Backup checksum verification.
- Database integrity verification.
- Backup rotation dry runs.
- Disposable backup deletion rehearsals.
- Corruption rejection before rotation.
- Protected legacy checkpoint preservation.
- Production backup inventory verification.
- Off-device archive transfer verification.

The off-device checkpoint contained:

| Category | Bundles |
| --- | --- |
| Raw telemetry | 6 |
| Historical aggregates | 4 |
| Persistent alerts | 3 |
| Total | 13 |

The compressed archive contained 35 files.

Its SHA-256 checksum matched after transfer to a
separate workstation.

The archive inventory was independently inspected.

Restoration directly from that particular workstation
archive was not rehearsed.

## 6. Production retention validation

The complete backup maintenance service successfully
executed all six configured stages.

The independently verified local backup inventory
following that execution was:

| Category | Retained | Policy limit |
| --- | --- | --- |
| Raw telemetry | 3 | 3 |
| Historical aggregates | 6 | 7 |
| Modern alerts | 4 | 7 |
| Legacy alert checkpoint | 1 | 1 |
| Total | 14 | 18 |

Raw backup deletion was exercised in production
following explicit authorization.

Secondary deletion safeguards were exercised using
disposable copies of genuine database backups.

No production aggregate or alert bundles qualified
for deletion during the recorded maintenance exercise.

The first scheduled execution of the complete backup
and rotation policy succeeded on December 17, 2026.

The raw telemetry rotation retained three verified
bundles and removed one expired bundle. Aggregate
rotation retained seven verified bundles. Alert rotation
retained five modern verified bundles and preserved the
legacy checkpoint. No secondary deletion was required.

The service reported success and exit status zero.

## 7. HTTP server reliability

An operational issue was observed in the original
single-threaded HTTP server.

A stalled connection could prevent unrelated requests
from completing.

Independent analytics execution remained functional,
indicating that the observed problem was associated
with HTTP request handling.

The serving implementation was revised to support
bounded concurrency and socket inactivity timeouts.

Validation of the revised implementation demonstrated:

| Test | Result |
| --- | --- |
| All dashboard and API endpoints | 12 of 12 passed |
| Stalled-client isolation | Pass |
| Idle connection timeout | Pass |
| Worker limit regression test | Pass |
| Concurrent analytical requests | Pass |

An adaptive API request completed in 382 milliseconds
while an idle client connection was open.

Three simultaneous analytical requests returned HTTP
200 in 512, 691, and 857 milliseconds.

The exact original stalled client was not identified.

## 8. Live adaptive analytics

Three resource baselines reached the required
24 qualifying historical training hours.

| Metric | Upper threshold | Detected anomalies |
| --- | --- | --- |
| CPU utilization | 23.0 percent | 2 |
| Memory utilization | 15.3 percent | 0 |
| CPU temperature | 44.4 degrees Celsius | 0 |

The two detected CPU observations were 37.0 percent
and 39.8 percent.

These were unusual relative to the learned statistical
baseline, not independently established failures.

The engine was validated using actual collected
historical observations.

## 9. Controlled reboot validation

A controlled system reboot was performed after checking
startup configuration, remote access, backup state,
and failed systemd units.

Successful recovery was confirmed through:

- A changed system boot identifier.
- Reset system uptime.
- Restored Tailscale connectivity.
- Successful remote SSH authentication.
- Active NetworkManager service.
- Active Pi-hole DNS service.
- Successful local DNS resolution.
- Active hockey scoreboard service.
- Active infrastructure dashboard service.
- Four restored infrastructure timers.
- Zero failed systemd units.
- Preserved headless startup configuration.
- Intact Git history and clean working tree.

Four telemetry snapshots were successfully collected
and persisted following startup.

All three collectors succeeded in each snapshot.

Physical scoreboard output was not independently
inspected during the recovery test.

## 10. Post-reboot API performance

| Endpoint | Response time |
| --- | --- |
| /api/health | 76 ms |
| /api/history?hours=24 | 287 ms |
| /api/network?hours=24 | 225 ms |
| /api/incidents?hours=24 | 546 ms |
| /api/adaptive | 323 ms |
| /api/operations | 197 ms |

All six requests returned HTTP 200.

Mean response time was approximately 276 milliseconds.

These are observed response times from one validation
session rather than formal load-test benchmarks.

## 11. Validation limitations

The following remain outside the completed validation
scope:

- Extended production load testing.
- Long-duration HTTP reliability testing.
- Multi-host deployment.
- Public Internet exposure.
- External alert notification delivery.
- Automated off-device backup transfer.
- Full restoration from the workstation archive.
- Production raw telemetry deletion.
- Production secondary backup deletion above the
  configured retention limits.

## 12. Release assessment

The recorded application checkpoint demonstrated
successful core functionality, automated monitoring,
historical analysis, backup maintenance, concurrent
HTTP serving, and controlled system recovery.

The platform is suitable for its intended private,
single-host monitoring environment.

The remaining release work concerns documentation,
installation reproducibility, repository privacy,
licensing, and publication.

## Portable release candidate validation

The subsequent release preparation used a separate source
directory and isolated test home on the reference Raspberry Pi.

| Metric | Result |
| --- | --- |
| Regression tests passed | 576 |
| Regression tests failed | 0 |
| Regression suite duration | 98.77 seconds |
| Deployment files rendered | 13 |
| Deployment renderer regression tests | 7 passed |
| Systemd syntax verification | Passed |
| Alternate hostname simulation | Passed |
| Independent physical host deployment | Not yet validated |

These results describe isolated release validation, not
a replacement of the existing production deployment.
