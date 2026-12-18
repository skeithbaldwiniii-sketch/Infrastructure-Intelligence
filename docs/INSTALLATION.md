# Installation and Deployment

## 1. Deployment status

Infrastructure Intelligence has been validated on a
Raspberry Pi 4 running Debian Linux.

The existing production deployment is operational.
A fully independent fresh installation on another host
has not yet been validated.

The supplied systemd templates support rendering for
a non-root installation account and project directory.

## 2. Environment requirements

- Linux with systemd.
- Python 3.13.
- SQLite support in Python.
- Python virtual environment support.
- A dedicated non-root operating account.
- Sufficient database and backup storage.
- Linux network diagnostic utilities.
- Raspberry Pi hardware utilities where applicable.
- Administrative access for service installation.

The validated deployment uses ARM64 Linux.

## 3. Python environment

From the repository root:

    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    python -m pip install -r requirements-dev.txt

Run the regression suite:

    python -m pytest tests/ -q

The reference production checkpoint passed 534 tests.
The portable release candidate passed 576 tests in
an isolated staging environment.

## 4. Standalone collector validation

Inspect individual collector results:

    python -m collectors.system_metrics
    python -m collectors.host_health
    python -m collectors.network_metrics

Inspect a coordinated snapshot:

    python -m collectors.snapshot

Review the observations and collector execution outcomes
before configuring persistent collection.

## 5. Host configuration

The hostname defaults to the local operating system hostname.

Network and monitored service configuration can be supplied
through environment variables:

- INFRA_GATEWAY: optional IPv4 gateway override.
  Otherwise the gateway is discovered from the routing table.
- INFRA_LOCAL_DNS: optional DNS resolver address.
  Otherwise the first valid resolver in /etc/resolv.conf is used.
- INFRA_SERVICE_POLICY: JSON mapping of systemd service names
  to expected active or inactive states.

The default service policy monitors systemd-journald.service.

An optional private configuration file can be created at:

    config/local.env

Example configuration:

    INFRA_SERVICE_POLICY='{"ssh.service":"active"}'

For manual CLI execution, export the applicable variables
before starting Python. Rendered systemd services read the
optional configuration file automatically.

For a deployment running a local DNS resolver, explicitly
configure its address when necessary. The system resolver
and external DNS probe may otherwise use the same server,
so their measurements are not necessarily independent.

Unavailable network targets are recorded as unknown,
rather than fabricated measurements.

Keep the service policy consistent across collectors,
analytics, and historical aggregation. Changing an existing
deployment's policy may require coordinated historical
archive reconstruction or migration.

Do not modify the host network solely to match a
monitoring configuration.

## 6. Runtime directory layout

The reference deployment uses:

    data/
        telemetry.sqlite3
        archive/
            aggregates.sqlite3
        alerts/
            alerts.sqlite3

Backup storage is maintained separately:

    ~/infrastructure_backups/
        rolling/
        archive/
        alerts/

Runtime directories require private permissions and
ownership by the application account.

Production databases and backups must not be committed
to version control.

## 7. Database initialization

The production telemetry database uses schema version 2.

The original database.storage initializer creates a
version 1 database and is not sufficient by itself for
modern snapshot persistence.

The production migration interface requires a separate
verified version 1 backup, its SHA-256 checksum, and
explicit authorization before applying migration.

Do not execute the production migration interface
against an existing version 2 database.

Historical archive initialization requires the earliest
eligible source hour and a closed observation window.

The persistent alert store requires explicit
initialization and a consistent host identity.

An isolated fresh-install rehearsal must validate the
complete initialization sequence before it is presented
as a general deployment procedure.

## 8. Systemd deployment

Portable unit templates are located under:

    deployment/systemd/

The deployment includes five services, four timers,
and four backup service drop-in configurations.

From the repository root, as the intended non-root account:

    python -m scripts.render_systemd --output "$HOME/infrastructure-systemd-units"

The output directory must not already exist.

The renderer substitutes the installation account,
project directory, Python interpreter, and backup paths.
It does not install units or modify running services.

Validate the generated units:

    systemd-analyze verify "$HOME"/infrastructure-systemd-units/*.service "$HOME"/infrastructure-systemd-units/*.timer

Before installation:

1. Review the rendered account and paths.
2. Confirm runtime directory ownership and permissions.
3. Confirm database schema and application compatibility.
4. Verify service write-path restrictions.
5. Validate standalone collection.
6. Validate database backup creation.
7. Review the backup deletion policies.
8. Review all generated service and timer definitions.

Do not install the unrendered source templates.

Install reviewed rendered units under the appropriate
systemd configuration directory only after all deployment
prerequisites have been satisfied.

Deployment paths containing spaces or special characters
are not currently supported by the renderer.

Backup rotation drop-ins contain destructive maintenance
commands and require deliberate administrator approval.

### Legacy alert backup protection

Installations restoring verified legacy alert backups may
configure their exact bundle names through:

    INFRA_PROTECTED_ALERT_BACKUPS='["alerts_20000101T000000Z_a1b2c3d4"]'

The value is a JSON list of explicitly protected legacy
alert bundle names. Configure this only when applicable,
using the actual verified bundle names.

Unrecognized, missing, or corrupt protected bundles
block secondary backup deletion.

## 9. Dashboard access

The reference dashboard binds to:

    http://127.0.0.1:8765/

Remote access should use a trusted SSH tunnel.

    ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 USER@HOST

The dashboard is not intended for public Internet
exposure.

## 10. Deployment acceptance criteria

Before considering a deployment operational, verify:

- Successful regression tests.
- Successful unified snapshot collection.
- Correct database schema versions.
- Database integrity and foreign key consistency.
- Successful historical publication.
- Persistent shadow alert ingestion.
- Verified backups of all three databases.
- Successful dashboard and API responses.
- Correct systemd scheduling.
- Recovery following a controlled reboot.

See OPERATIONS.md and VALIDATION.md for administration
guidance and recorded reference deployment results.
