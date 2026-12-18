CREATE TABLE system_metrics (
    schema_version INTEGER NOT NULL
        CHECK (schema_version = 1),

    timestamp_utc TEXT NOT NULL,
    hostname TEXT NOT NULL
        CHECK (length(hostname) > 0),

    cpu_percent REAL NOT NULL
        CHECK (cpu_percent BETWEEN 0 AND 100),
    cpu_logical_cores INTEGER NOT NULL
        CHECK (cpu_logical_cores > 0),

    memory_total_bytes INTEGER NOT NULL
        CHECK (memory_total_bytes > 0),
    memory_available_bytes INTEGER NOT NULL
        CHECK (memory_available_bytes >= 0),
    memory_used_bytes INTEGER NOT NULL
        CHECK (memory_used_bytes >= 0),
    memory_percent REAL NOT NULL
        CHECK (memory_percent BETWEEN 0 AND 100),

    swap_total_bytes INTEGER NOT NULL
        CHECK (swap_total_bytes >= 0),
    swap_used_bytes INTEGER NOT NULL
        CHECK (swap_used_bytes >= 0),
    swap_percent REAL NOT NULL
        CHECK (swap_percent BETWEEN 0 AND 100),

    disk_mountpoint TEXT NOT NULL,
    disk_total_bytes INTEGER NOT NULL
        CHECK (disk_total_bytes > 0),
    disk_used_bytes INTEGER NOT NULL
        CHECK (disk_used_bytes >= 0),
    disk_free_bytes INTEGER NOT NULL
        CHECK (disk_free_bytes >= 0),
    disk_percent REAL NOT NULL
        CHECK (disk_percent BETWEEN 0 AND 100),

    uptime_seconds INTEGER NOT NULL
        CHECK (uptime_seconds >= 0),

    CHECK (
        memory_used_bytes + memory_available_bytes
        = memory_total_bytes
    ),

    CHECK (swap_used_bytes <= swap_total_bytes),

    CHECK (
        disk_used_bytes + disk_free_bytes
        <= disk_total_bytes
    ),

    PRIMARY KEY (hostname, timestamp_utc)

) STRICT, WITHOUT ROWID;
