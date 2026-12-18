# Disaster Recovery

## 1. Recovery objectives

Recovery procedures prioritize:

- Preservation of original database evidence.
- Verified backup integrity.
- Recovery into isolated destinations.
- Consistent historical provenance.
- Prevention of unintended data loss.
- Controlled restoration of automated services.

Backup creation and isolated restoration have been
validated in the reference deployment.

Complete production disaster recovery from a separate
workstation archive has not yet been rehearsed.

## 2. Recovery assets

The platform maintains three production databases:

| Database | Contents |
| --- | --- |
| telemetry.sqlite3 | Raw observations |
| aggregates.sqlite3 | Historical summaries |
| alerts.sqlite3 | Persistent monitoring state |

Verified recovery bundles are maintained in:

    ~/infrastructure_backups/rolling/
    ~/infrastructure_backups/archive/
    ~/infrastructure_backups/alerts/

The recovery inventory also includes an independently
stored off-device archive.

The database backups do not constitute a full operating
system image.

## 3. Backup bundle formats

### Raw telemetry

Modern raw backup bundles contain:

- telemetry.sqlite3
- verification.json
- SHA256SUMS

### Historical aggregates

Aggregate backup bundles contain:

- aggregates.sqlite3
- verification.json

The database checksum is recorded in the verification
metadata rather than a separate checksum manifest.

### Persistent alerts

Alert backup bundles contain:

- alerts.sqlite3
- verification.json
- SHA256SUMS

The oldest alert checkpoint uses a legacy naming and
metadata format and is protected from automatic rotation.

## 4. Routine backup verification

From the project directory with the virtual environment
activated:

    python -m scripts.backup_rotation --keep 3

    python -m scripts.secondary_backup_rotation \
        --category archive --keep 7

    python -m scripts.secondary_backup_rotation \
        --category alerts --keep 7

These commands verify managed bundles in dry-run mode.

They do not remove backup bundles.

Individual aggregate backup verification:

    python -m scripts.backup_aggregate_archive \
        --verify "$BUNDLE"

Individual alert backup verification:

    python -m scripts.backup_alert_store \
        --verify "$BUNDLE"

Set BUNDLE to the specific existing backup directory
being inspected.

Do not use an unverified or incomplete bundle for
production recovery.

## 5. Off-device recovery checkpoints

A separate recovery computer protects against failure
of the primary host and its storage device.

For each transferred archive:

1. Record the source archive SHA-256 checksum.
2. Transfer the archive and checksum manifest.
3. Recalculate the checksum at the destination.
4. Confirm an exact checksum match.
5. Inspect the archive inventory.
6. Preserve the original recovery package.
7. Rehearse restoration using disposable copies.

Store off-device backups in a trusted location.

Archive readability and checksum agreement establish
transfer integrity but do not independently prove
successful application restoration.

## 6. Recovery incident procedure

If production database corruption or storage failure
is suspected:

1. Stop automated writers using the affected databases.
2. Prevent backup rotation during the investigation.
3. Preserve database files and any SQLite sidecars.
4. Record service logs and filesystem conditions.
5. Identify candidate recovery bundles.
6. Verify candidate backup integrity.
7. Create isolated restoration copies.
8. Validate the restored database schemas and contents.
9. Reconcile historical source windows and alert state.
10. Authorize any production replacement separately.

Never overwrite the only remaining copy of a damaged
database.

Do not manually remove SQLite journal or WAL files as
a substitute for database recovery.

## 7. Isolated restoration

Restoration rehearsals must use disposable destinations
that cannot alias live production database paths.

Validate each recovered database using:

- Physical SHA-256 checksums.
- SQLite integrity_check.
- SQLite foreign_key_check.
- Expected schema version.
- Expected table structure.
- Observation and record counts.
- Logical backup verification where available.
- Source provenance and checkpoint consistency.

Raw telemetry bundle verification includes original
backup-directory identity checks.

When relocating such bundles for a rehearsal, preserve
the original metadata and document any necessary
changes to disposable verification copies.

Do not weaken checksum or path safeguards to force a
restoration to succeed.

## 8. Coordinated database recovery

The three databases are backed up sequentially.

They are not a single atomic cross-database snapshot.

Restoration must account for the relationship between
raw telemetry, historical aggregates, and persistent
alert source windows.

Selecting the newest backup from each category does not
automatically establish consistency.

Historical aggregate and alert provenance must be
reconciled with the recovered raw observations.

If reconciliation fails, preserve the candidate copies
and investigate before resuming automated writers.

## 9. Disable automatic rotation during recovery

The following backup service drop-ins authorize
automatic deletion:

    30-telemetry-rotation.conf
    40-secondary-rotation.conf

An administrator may disable these installed drop-ins
during recovery and reload systemd configuration.

Verify the resulting service command sequence before
running backup maintenance.

Disabling future rotation does not recover bundles
already deleted.

## 10. Recovery acceptance criteria

Before returning to normal operation, confirm:

- All recovered databases pass integrity checks.
- Historical provenance remains consistent.
- Alert checkpoints match their source observations.
- The original recovery evidence remains preserved.
- Runtime ownership and permissions are correct.
- Telemetry collection resumes successfully.
- Historical and alert processing resume successfully.
- Dashboard and API endpoints respond normally.
- New verified backups can be created.

Re-enable automatic rotation only after confirming
that the recovered environment is operational.

## 11. Known limitations

Off-device transfers remain manual.

Backup retention is based on bundle count rather
than distinct calendar days.

Production raw telemetry deletion remains disabled.

A full live database replacement is an administrator-
authorized recovery operation, not an automatic
application capability.
