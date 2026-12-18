# Changelog

## 1.0.0 - 2026-12-17

### Telemetry and data engineering

- Implemented coordinated system, hardware, and network collectors.
- Added validated transactional snapshot persistence.
- Introduced versioned database schemas and controlled migration.
- Added database capacity and integrity safeguards.
- Implemented provenance-aware hourly and daily aggregation.

### Analytics

- Added descriptive and robust statistical analysis.
- Implemented DNS and connectivity performance analysis.
- Added service availability and hardware diagnostics.
- Implemented contextual incident investigation.
- Added adaptive resource anomaly detection.
- Implemented persistent shadow-mode alert monitoring.

### Dashboard

- Added six analytical dashboard views and JSON APIs.
- Implemented historical visualizations and coverage reporting.
- Added bounded concurrent HTTP request handling.
- Added socket inactivity timeouts and stalled-client isolation.

### Infrastructure and reliability

- Deployed automated systemd services and timers.
- Added least-privilege dashboard service restrictions.
- Implemented verified online database backups.
- Validated isolated restoration and backup rotation.
- Added configurable protected legacy alert checkpoint retention.
- Verified an off-device recovery archive.
- Completed controlled reboot and post-reboot validation.

### Validation

- Recorded 534 passing production regression tests.
- Validated 576 tests in the portable release candidate.
- Confirmed successful scheduled backup rotation.
- Added portable systemd rendering and runtime configuration.
- Verified a complete off-device private Git history backup.
- Validated all 12 dashboard and API endpoints.
- Verified all three production databases.
- Confirmed recovery of six core services and four timers.
- Validated live adaptive baselines using historical telemetry.

### Known limitations

- Manual off-device backup transfers.
- Shadow-only alert notifications.
- Deployment-specific configuration still requires operator review.
- No validated general-purpose fresh installation yet.
- Production raw telemetry deletion disabled.
- Extended reliability and load testing remain pending.
