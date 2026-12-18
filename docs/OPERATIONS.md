# Operations Manual

## 1. Operating environment

Infrastructure Intelligence is deployed as a collection
of systemd services and timers on an always-on Linux host.

Administrative commands should be executed from the
project directory using its Python virtual environment.

    cd ~/infrastructure_intelligence
    source .venv/bin/activate

Application services run under a non-root account.

Administrative privileges are required for systemd
configuration changes and service management.

## 2. Routine health checks

Inspect infrastructure services:

    systemctl list-units 'infrastructure-*' --all --no-pager

Inspect failed systemd units:

    systemctl --failed --no-pager

Inspect scheduled executions:

    systemctl list-timers 'infrastructure-*' --all --no-pager

Inspect available storage:

    df -h data
    du -sh data
    du -sh ~/infrastructure_backups/{rolling,archive,alerts}

Inspect repository status:

    git status --short --branch
    git log -1 --oneline

## 3. Automation schedules

| Component | Schedule | Persistent timer |
| --- | --- | --- |
| Telemetry | Every minute | No |
| Aggregation | Hourly at :06:30 UTC | Yes |
| Shadow alerts | Hourly at :08:30 UTC | Yes |
| Backups | Daily at 03:15:20 local time | Yes |
| Dashboard | Continuous service | Not applicable |

Persistent timers recover missed scheduled activations.

They do not reconstruct observations that were never
collected while the system was unavailable.

Historical aggregation and alert ingestion implement
bounded catch-up processing.

## 4. Service logs

Inspect recent telemetry collection:

    journalctl -u infrastructure-telemetry.service -n 50 --no-pager

Inspect historical aggregation:

    journalctl -u infrastructure-aggregation.service -n 50 --no-pager

Inspect persistent shadow monitoring:

    journalctl -u infrastructure-alerts.service -n 50 --no-pager

Inspect backup maintenance:

    journalctl -u infrastructure-backup.service -n 100 --no-pager

Inspect dashboard activity:

    journalctl -u infrastructure-dashboard.service -n 50 --no-pager

Add the -b argument to limit journal output to the
current system boot.

## 5. Dashboard access

The dashboard listens on:

    http://127.0.0.1:8765/

For remote administration, establish an SSH tunnel
from a trusted workstation:

    ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 USER@HOST

Replace USER and HOST with the authorized remote
account and reachable host address.

Keep the tunnel running while accessing the dashboard
through the workstation's local browser.

The dashboard does not require public port forwarding.

Available analytical pages:

| Route | Purpose |
| --- | --- |
| / | Operational overview |
| /history | Resource history |
| /network | Network diagnostics |
| /incidents | Incident investigation |
| /adaptive | Statistical anomaly detection |
| /operations | Automation and backup status |

The dashboard is intended for trusted private access.

## 6. Dashboard troubleshooting

Check service state:

    systemctl status infrastructure-dashboard.service --no-pager

Check the HTTP listener:

    ss -ltn 'sport = :8765'

Test the HTTP endpoint:

    curl --noproxy '*' --max-time 10 http://127.0.0.1:8765/

Inspect the current process:

    systemctl show infrastructure-dashboard.service -p MainPID -p NRestarts

If the HTTP server is unresponsive, collect process,
journal, socket, memory, and CPU diagnostics before
restarting it.

The server supports four concurrent request slots
with a five-second socket inactivity timeout.

When all slots are occupied, additional connections
may be closed.

The socket timeout does not impose a hard deadline
on analytical computation.

After collecting diagnostic evidence, an administrator
may restart the dashboard:

    sudo systemctl restart infrastructure-dashboard.service

This does not restart the telemetry, DNS, or scoreboard
services.

## 7. Telemetry collection

Inspect a unified snapshot without requesting persistence:

    python -m collectors.snapshot

Inspect automated telemetry service results:

    systemctl show infrastructure-telemetry.service \
        -p Result -p ExecMainStatus -p ExecMainExitTimestamp

Successful collection means the diagnostic observations
were acquired and stored.

It does not necessarily mean every monitored resource
or network probe was healthy.

## 8. Historical processing

Historical aggregation operates on eligible closed
observation windows.

The deployed service limits catch-up to six hourly
windows and two daily windows per invocation.

Inspect the aggregation plan without applying changes:

    python -m scripts.archive_catchup

The alert service reconciles up to six eligible hourly
windows and audits up to 24 historical hours per run.

Alert monitoring remains in shadow mode.

Do not interpret the absence of alert events as proof
that no infrastructure interruptions occurred.

## 9. Backup maintenance

The daily backup service performs six sequential stages:

1. Create a verified raw telemetry backup.
2. Create a verified aggregate archive backup.
3. Create a verified alert store backup.
4. Rotate raw telemetry backups.
5. Rotate aggregate archive backups.
6. Rotate modern alert backups.

All creation stages must succeed before rotation begins.

The validated retention limits are three raw bundles,
seven aggregate bundles, seven modern alert bundles,
and one protected legacy alert checkpoint.

The legacy checkpoint is excluded from ordinary alert
backup rotation.

Inspect the deployed command sequence:

    systemctl show infrastructure-backup.service \
        -p ExecStart --no-pager

Inspect backup verification and rotation plans:

    python -m scripts.backup_rotation --keep 3

    python -m scripts.secondary_backup_rotation \
        --category archive --keep 7

    python -m scripts.secondary_backup_rotation \
        --category alerts --keep 7

These rotation commands default to dry-run mode.
They verify managed bundles without deleting them.

Participating maintenance processes use filesystem
locks to prevent overlapping operations.

Starting the deployed backup service manually also
executes its authorized rotation stages.

Do not start it merely to inspect the backup inventory.

Off-device backup transfers remain manual.

## 10. Capacity management

Monitor filesystem utilization, database growth,
backup consumption, and available storage.

Capacity safeguards prevent guarded operations from
continuing when configured limits are reached.

Backup retention limits the number of recovery bundles,
not the size of the live production database.

Production raw telemetry deletion remains disabled.

SQLite deletion does not necessarily reduce physical
database file size immediately.

Do not manually truncate or remove database files
to resolve storage pressure.

## 11. Adaptive analytics

The adaptive dashboard evaluates CPU utilization,
memory utilization, and CPU temperature.

Baseline readiness requires sufficient historical
training coverage.

A provisional baseline is not an application failure.

An anomaly indicates a measurement exceeding the
statistically derived upper threshold.

Anomalies require contextual investigation and do
not independently establish a service failure.

## 12. Controlled reboot

Before rebooting:

- Verify recent database backups.
- Confirm SSH and networking startup configuration.
- Confirm availability of a fallback access method.
- Inspect failed services and pending systemd jobs.
- Record the current boot identifier.

Inspect the boot identifier:

    cat /proc/sys/kernel/random/boot_id

A controlled reboot interrupts the monitored services
and may temporarily interrupt DNS and remote access.

Following reboot, verify core services, infrastructure
timers, DNS resolution, database integrity, telemetry
collection, and dashboard availability.

See VALIDATION.md for the recorded production
recovery exercise.

## 13. Operational boundaries

Do not modify live database files while automated
services are using them.

Do not enable production data deletion without a
separate approved retention and recovery procedure.

Do not expose the HTTP dashboard directly to the
public Internet.

Do not disable existing monitored services solely
to simplify infrastructure monitoring.

Document configuration changes and verify deployed
definitions against their version-controlled sources.
