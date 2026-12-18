# System Architecture

## 1. Design objectives

Infrastructure Intelligence provides low-overhead monitoring,
historical data engineering, and statistical analytics for
always-on Linux systems.

The architecture prioritizes:

- Observation integrity.
- Collector failure isolation.
- Historical reproducibility.
- Bounded resource consumption.
- Operational independence.
- Verified recovery.
- Explicit representation of missing data.

## 2. Logical architecture

    Linux host
        |
        +-- System metrics
        +-- Hardware and service health
        +-- Network diagnostics
        |
        v
    Unified telemetry snapshots
        |
        v
    Measurement validation
        |
        v
    Raw telemetry database
        |
        +-- Historical query engine
        |       |
        |       +-- Statistical analytics
        |       +-- Incident investigation
        |       +-- Adaptive anomaly detection
        |
        +-- Historical aggregation
        |       |
        |       +-- Aggregate archive
        |
        +-- Persistent alert ingestion
                |
                +-- Alert store

    Analytics and persistent storage
        |
        v
    Private dashboard and JSON API

    Supporting infrastructure:
        Systemd automation
        Maintenance locking
        Database capacity safeguards
        Verified backups
        Bounded backup retention

## 3. Acquisition layer

Three coordinated collectors acquire system observations.

| Collector | Module | Responsibility |
| --- | --- | --- |
| System | collectors/system_metrics.py | Resource utilization |
| Hardware | collectors/host_health.py | Hardware and service health |
| Network | collectors/network_metrics.py | Connectivity and DNS diagnostics |

The unified snapshot implementation resides in
collectors/snapshot.py.

Snapshots contain unique identifiers, host identity,
UTC timestamps, collector execution durations, collection
status, and structured observations.

Collector execution failures are isolated from other
collectors.

A successfully executed diagnostic may still report an
unhealthy infrastructure condition.

## 4. Persistence layer

The platform maintains three SQLite databases.

### Raw telemetry

Runtime location:

    data/telemetry.sqlite3

Core tables:

- collection_runs
- collector_results
- system_metrics (legacy observations)

The version 2 telemetry schema separates collection runs
from individual collector results.

Transactional persistence, measurement validation,
foreign keys, and snapshot identity safeguards protect
observation integrity.

### Historical aggregate archive

Runtime location:

    data/archive/aggregates.sqlite3

Core tables:

- hourly_aggregates
- daily_aggregates

Historical aggregation preserves source provenance.

Daily summaries combine verified hourly observations
using mergeable statistics and sample weighting.

### Persistent alert store

Runtime location:

    data/alerts/alerts.sqlite3

Core tables:

- alert_events
- checkpoint
- source_hours

The alert store preserves lifecycle state, source-window
fingerprints, and ingestion progress.

External notifications remain disabled.

## 5. Historical processing

The read-only historical query engine resides in
analytics/history.py.

Bounded historical extraction provides observations for
statistical analysis, visualizations, and operational
reporting.

Hourly publication follows extraction, aggregation,
validation, and persistence stages.

Daily publication relies on verified hourly summaries.

Automated catch-up processes bounded numbers of eligible
historical windows during each invocation.

## 6. Analytics layer

| Subsystem | Primary modules |
| --- | --- |
| Resource statistics | system, robust |
| Network statistics | network, connectivity |
| DNS analysis | dns, dns_diagnostics |
| Hardware diagnostics | host_diagnostics |
| Service availability | availability |
| Historical aggregation | aggregation, daily |
| Statistical baselines | baselines, adaptive |
| Incident investigation | incidents, incident_triage, incident_context |
| Operational health | health_report |
| Persistent monitoring | alert_lifecycle, alert_ingestion, alert_store |

### Adaptive anomaly detection

Historical training observations precede the evaluation
interval.

The adaptive engine examines up to 48 preceding training
hours and requires at least 24 qualifying hours.

A qualifying hour requires at least 30 valid observations.

Upper thresholds use the historical median, median
absolute deviation, and metric-specific minimum deviation
floors.

The threshold is calculated as:

    median + max(6 * 1.4826 * MAD, minimum deviation)

The adaptive resource metrics are:

- CPU utilization.
- Memory utilization.
- CPU temperature.

Insufficient training coverage prevents threshold
publication.

Anomaly counts, baseline readiness, and evaluation
coverage are distinguished explicitly.

The engine is statistical rather than a trained
machine-learning model.

### Incident investigation

Incident investigation aligns observations through exact
snapshot identity.

Contextual resource, hardware, service, and connectivity
measurements support investigation of affected windows.

Observed co-occurrence does not establish causation.

## 7. Persistent shadow monitoring

Availability monitoring evaluates sequential network
probe observations.

The lifecycle policy opens an alert after three
consecutive failures and resolves an open alert after
two consecutive successful observations.

Missing observations and interrupted sequences are
represented explicitly.

Persistent checkpoints allow monitoring to continue
across separate scheduled executions.

Source-window fingerprints and transactional updates
protect ingestion consistency.

Alert state is persisted without external notification.

## 8. Presentation layer

The dashboard entry point is:

    scripts/serve_dashboard.py

Specialized modules provide six analytical views:

| View | Responsibility |
| --- | --- |
| Overview | Operational health |
| History | Resource utilization |
| Network | Connectivity and latency |
| Incidents | Contextual investigation |
| Adaptive | Statistical anomaly detection |
| Operations | Automation, backups, and storage |

Each view has a corresponding JSON API endpoint.

Validated HTTP server configuration:

- Loopback address: 127.0.0.1
- TCP port: 8765
- Concurrent request slots: 4
- Socket inactivity timeout: 5 seconds

Bounded concurrent request handling is implemented in
scripts/dashboard_server.py.

Stalled connections do not prevent unrelated requests
from being served when worker capacity remains available.

Excess connections are closed when all worker slots
are occupied.

Socket timeouts do not impose computation deadlines.

The dashboard is read-only and intended for private access.

## 9. Automation layer

Systemd coordinates recurring infrastructure work.

| Service | Responsibility | Frequency |
| --- | --- | --- |
| infrastructure-telemetry | Snapshot persistence | Every minute |
| infrastructure-aggregation | Historical publication | Hourly |
| infrastructure-alerts | Shadow alert ingestion | Hourly |
| infrastructure-backup | Verified backup maintenance | Daily |
| infrastructure-dashboard | Private HTTP serving | Persistent |

Deployment definitions reside under:

    deployment/systemd/

Hourly aggregation and alert ingestion operate on eligible
closed historical windows.

Portable systemd templates are rendered for the installation
account and paths. Runtime configuration centralizes monitored
service policy and supports network target overrides.

## 10. Backup maintenance

The production maintenance service performs six sequential
stages:

1. Create and verify raw telemetry backup.
2. Create and verify aggregate archive backup.
3. Create and verify alert store backup.
4. Rotate verified raw telemetry backups.
5. Rotate verified aggregate backups.
6. Rotate verified modern alert backups.

Retention limits:

| Category | Retained bundles |
| --- | --- |
| Raw telemetry | 3 |
| Historical aggregates | 7 |
| Modern alerts | 7 |
| Protected legacy alert checkpoint | 1 |

Participating maintenance processes use filesystem locks.

Managed backup bundles are verified before older copies
become eligible for deletion.

Earlier maintenance command failures prevent subsequent
commands from executing during that invocation.

Rotation is not transactional across all backup categories.

Retention counts describe backup bundles rather than
distinct calendar days.

Production database records are not deleted by backup
rotation.

## 11. Security and trust boundaries

Application services execute under a non-root account.

Systemd restrictions reduce filesystem write access,
Linux capabilities, and unnecessary privileges.

Database and backup files use private permissions.

The dashboard binds only to loopback and supports remote
access through trusted SSH tunnels.

Runtime databases, backup archives, credentials, and
virtual environments remain outside version control.

The architecture assumes a trusted host administrator.

It is not designed for direct public Internet exposure
or multi-tenant operation.

## 12. Failure handling

| Failure condition | Intended behavior |
| --- | --- |
| Collector failure | Isolate and report |
| Invalid measurement | Reject invalid persistence |
| Duplicate or conflicting snapshot | Protect stored identity |
| Incomplete historical window | Avoid premature finalization |
| Insufficient training coverage | Withhold adaptive threshold |
| Missing observations | Represent coverage gaps |
| Corrupt managed backup | Abort affected rotation |
| Insufficient storage | Reject guarded maintenance |
| Stalled HTTP client | Enforce socket inactivity timeout |
| Dashboard process failure | Systemd restart policy |
| System reboot | Restore enabled services and timers |

## 13. Architectural trade-offs

SQLite reduces deployment complexity and resource
consumption, but the platform primarily targets one host.

Standard-library HTTP serving avoids external framework
dependencies, but is not a public-facing web platform.

Robust statistical baselines are interpretable and
lightweight, but require representative historical data.

Separate databases isolate responsibilities while
requiring coordinated recovery procedures.

Off-device backups currently require manual transfer.

Production raw telemetry deletion remains disabled.

The design prioritizes correctness, observability,
recoverability, and maintainability over distributed scale.
