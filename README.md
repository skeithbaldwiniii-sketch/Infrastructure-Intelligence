# Infrastructure Intelligence

A lightweight infrastructure monitoring, data engineering,
and statistical analytics platform for always-on Linux systems.

Infrastructure Intelligence transforms system, hardware,
service, and network telemetry into validated historical
datasets, operational health reports, statistical baselines,
incident investigations, and a private analytical dashboard.

The platform was developed and validated on a Raspberry Pi 4
running Debian Linux while supporting existing DNS and
hockey scoreboard services.

## Project highlights

- Automated minute-level telemetry collection.
- Three coordinated telemetry collectors.
- Transactional, versioned SQLite storage.
- Provenance-aware hourly and daily aggregation.
- Network connectivity and DNS performance analysis.
- Cross-system incident investigation.
- Adaptive statistical anomaly detection.
- Persistent shadow-mode availability monitoring.
- Six-page web dashboard and JSON API.
- Verified database backup and bounded backup retention.
- Hardened systemd deployment.
- Controlled reboot and recovery validation.

## Architecture

    Linux host
        |
        +-- System metrics collector
        +-- Hardware and service health collector
        +-- Network diagnostics collector
        |
        v
    Unified telemetry snapshots
        |
        v
    Validated SQLite persistence
        |
        +-- Historical query engine
        +-- Hourly and daily aggregation
        +-- Statistical baselines
        +-- Connectivity analytics
        +-- Incident investigation
        +-- Persistent shadow alerts
        |
        v
    Private dashboard and JSON API

    Supporting infrastructure:
        systemd automation
        database capacity safeguards
        verified backups
        retention policies
        remote administration

See [System Architecture](docs/ARCHITECTURE.md)
for additional design details.

## Telemetry collection

### System resources

- CPU utilization
- Memory and swap utilization
- Filesystem utilization
- System uptime

### Hardware and application health

- Raspberry Pi CPU temperature
- Hardware throttling and power-related flags
- Expected systemd service states
- Collector availability and execution duration

### Network diagnostics

- Local and external DNS resolution
- DNS response latency
- Gateway connectivity and latency
- IPv4 and IPv6 connectivity
- Network interface counters
- Packet loss and diagnostic failures

Observations use UTC timestamps and unique snapshot
identifiers. Collector failures are isolated and represented
explicitly rather than silently discarded.

A successfully executed diagnostic can still report an
unhealthy infrastructure condition.

## Data engineering

The platform maintains three separate SQLite databases.

| Database | Responsibility |
| --- | --- |
| Telemetry | Raw snapshots and collector results |
| Aggregate archive | Verified hourly and daily summaries |
| Alert store | Persistent alert state and source checkpoints |

Data engineering safeguards include:

- Explicit schema versioning.
- Transactional writes.
- Measurement validation.
- Foreign key enforcement.
- Snapshot identity protection.
- Duplicate and conflict detection.
- Source-window fingerprinting.
- Bounded historical extraction.
- Incremental aggregation.
- Capacity and free-space safeguards.
- Verified online backups.

Historical aggregation preserves source provenance and
supports sample-weighted statistical summaries.

Production deletion of raw telemetry observations is
intentionally disabled.

## Statistical analytics

The analytics layer includes:

- Descriptive statistics.
- Percentile-based latency analysis.
- Median absolute deviation.
- Resource utilization baselines.
- Connectivity success and failure rates.
- Service availability assessments.
- Incident episode consolidation.
- Cross-collector contextual investigation.
- Adaptive upper-tail anomaly detection.

Adaptive anomaly detection uses historical observations,
minimum training coverage, robust statistics, and separate
evaluation windows.

The system distinguishes unavailable data, insufficient
training history, incomplete coverage, and evaluated
observations.

Statistical anomalies indicate unusual behavior relative
to the observed baseline. They do not independently
establish infrastructure failure or causation.

The adaptive engine is statistical rather than a trained
machine-learning model.

## Persistent shadow alerts

Availability monitoring evaluates consecutive network
probe outcomes and maintains persistent alert lifecycle
state across execution sessions.

The alert subsystem includes:

- Failure sequence evaluation.
- Recovery sequence evaluation.
- Checkpoint validation.
- Observation deduplication.
- Source-window reconciliation.
- Historical replay protection.
- Transactional event storage.

Monitoring operates in shadow mode. Alert events and state
are persisted, but external notifications are not sent.

## Dashboard

The private dashboard provides six analytical views.

| View | Purpose |
| --- | --- |
| Overview | Current operational health |
| Resource history | Historical CPU, memory and temperature |
| Network | Connectivity, latency and coverage |
| Incidents | Cross-system incident investigation |
| Adaptive | Learned thresholds and detected anomalies |
| Operations | Automation, backup inventory and storage |

Historical views support selectable one-hour, six-hour,
and twenty-four-hour analysis windows where applicable.

Each dashboard view has a corresponding JSON API.

### API endpoints

    /api/health
    /api/history?hours=24
    /api/network?hours=24
    /api/incidents?hours=24
    /api/adaptive
    /api/operations

The HTTP implementation uses the Python standard library
with bounded concurrent request processing and socket
inactivity timeouts.

The dashboard is read-only and binds to loopback.

## Automated operation

Systemd provides unattended execution.

| Component | Schedule |
| --- | --- |
| Telemetry collection | Every minute |
| Historical aggregation | Hourly |
| Persistent shadow monitoring | Hourly |
| Verified database backup | Daily |
| Dashboard | Persistent service |

The deployed services operate independently of the
infrastructure services being monitored.

## Backup and recovery

The daily maintenance service creates and verifies backups
of all three databases before applying backup rotation.

The validated retention configuration preserves:

| Category | Retained bundles |
| --- | --- |
| Raw telemetry | 3 |
| Historical aggregates | 7 |
| Modern alert backups | 7 |
| Protected legacy alert checkpoint | 1 |

Managed backup bundles undergo verification before
eligible older copies are removed.

Backup verification and restoration have been exercised
using isolated copies.

An off-device recovery checkpoint has also been transferred
and checksum-verified on a separate computer.

Backup retention does not delete records from production
databases.

## Security

The deployment incorporates:

- Non-root application execution.
- Private database and backup permissions.
- Read-only dashboard access.
- Loopback-only HTTP binding.
- SSH-based remote access.
- Systemd filesystem and privilege restrictions.
- Restricted Linux capabilities.
- Bounded concurrent HTTP requests.
- Socket inactivity timeouts.
- HTTP response security headers.
- Explicit maintenance authorization.

Runtime databases, local configuration, credentials,
virtual environments, and backup archives are excluded
from version control.

The dashboard is intended for trusted private access,
not direct public Internet exposure.

## Development setup

The validated environment uses Python 3.13 on ARM64 Linux.

Create a virtual environment:

    python3 -m venv .venv
    source .venv/bin/activate

Install runtime dependencies:

    python -m pip install -r requirements.txt

Install development dependencies:

    python -m pip install -r requirements-dev.txt

Run the regression suite:

    python -m pytest tests/ -q

### Dependencies

- Python standard library
- psutil 7.2.2
- pytest 9.2.0 (development)
- SQLite
- Linux systemd and diagnostic utilities

### Standalone collection

Inspect individual collector output:

    python -m collectors.system_metrics
    python -m collectors.host_health
    python -m collectors.network_metrics

Generate a unified telemetry snapshot:

    python -m collectors.snapshot

These commands allow inspection of collector output
without enabling scheduled production maintenance.

### Deployment

Systemd service and timer definitions are provided under:

    deployment/systemd/

Portable unit templates can be rendered using:

    python -m scripts.render_systemd --output "$HOME/infrastructure-systemd-units"

Runtime hostname, network targets, and monitored services
support host-specific configuration. See docs/INSTALLATION.md
for deployment instructions and limitations.

Production initialization, migration, and maintenance
commands should not be executed indiscriminately against
existing databases.

## Repository structure

    infrastructure_intelligence/
    |
    +-- collectors/     Telemetry acquisition
    +-- database/       Storage and integrity safeguards
    +-- analytics/      Statistical and historical analysis
    +-- scripts/        Runtime and maintenance components
    +-- deployment/     Systemd deployment definitions
    +-- tests/          Automated regression tests
    +-- docs/           Technical documentation

## Validation

The December 16, 2026 production validation checkpoint
demonstrated:

| Validation metric | Result |
| --- | --- |
| Automated regression tests | 534 passed |
| Dashboard and API endpoints | 12 passed |
| Database integrity checks | 3 passed |
| Core services recovered after reboot | 6 of 6 |
| Infrastructure timers restored | 4 of 4 |
| Failed systemd units after reboot | 0 |
| Live adaptive resource baselines | 3 ready |
| Concurrent analytics requests | Passed |
| Stalled-client recovery | Passed |

At the post-reboot validation checkpoint, the platform
contained 1,554 telemetry snapshots and 4,662 collector
results.

The six post-reboot API requests completed in approximately
76 to 546 milliseconds on the validated Raspberry Pi.

These results describe a specific deployment and
validation session, not guaranteed performance on every
host.

The portable release candidate subsequently passed 576
regression tests in an isolated staging environment.
This does not constitute a production deployment of the
portable release on an independent machine.

The complete scheduled backup and rotation policy
successfully executed on December 17, 2026, retaining
three raw telemetry backups, seven aggregate backups,
five modern alert backups, and the protected legacy
alert checkpoint.

## Known limitations

- External alert notifications are disabled.
- Off-device backup transfers remain manual.
- Adaptive baselines have limited historical training data.
- Production raw telemetry retention remains disabled.
- Backup retention is based on bundle count rather than
  distinct calendar days.
- Deployment configuration requires adaptation for
  additional hosts.
- The HTTP server is designed for private access.
- Extended load and long-duration reliability testing
  remain future validation opportunities.

## Development status

Version 1.0.0.

Core implementation, automated testing, production
deployment, backup recovery, live analytics, and controlled
reboot validation are complete.

The current release phase focuses on documentation,
reproducibility, and repository publication.
