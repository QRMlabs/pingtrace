CREATE EXTENSION IF NOT EXISTS timescaledb;

-- 1. Monitored Targets (e.g., 1.1.1.1, google.com, or internal gateways)
CREATE TABLE IF NOT EXISTS targets (
    id SERIAL PRIMARY KEY,
    host VARCHAR(255) NOT NULL UNIQUE,
    alias VARCHAR(255),
    protocol VARCHAR(8) NOT NULL DEFAULT 'icmp', -- 'icmp', 'udp', or 'tcp'
    interval_sec REAL NOT NULL DEFAULT 1.0,
    warn_ms REAL NOT NULL DEFAULT 100.0,
    bad_ms REAL NOT NULL DEFAULT 200.0,
    fail_threshold INT NOT NULL DEFAULT 3,     -- Consecutive drops before marking DOWN
    recover_threshold INT NOT NULL DEFAULT 2,  -- Consecutive replies before marking UP
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Live Hop State & Hysteresis Tracker (Powers Terminal/NOC View & Hop Table)
CREATE TABLE IF NOT EXISTS hop_states (
    target_id INT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    hop_number INT NOT NULL,
    ip_address VARCHAR(64) NOT NULL,
    hostname VARCHAR(255),
    status VARCHAR(10) NOT NULL DEFAULT 'UP',  -- 'UP' or 'DOWN'
    consecutive_fails INT NOT NULL DEFAULT 0,
    consecutive_ok INT NOT NULL DEFAULT 0,
    last_rtt_ms REAL,
    state_changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (target_id, hop_number)
);

-- 3. Time-Series Ping History (Powers Stacked Graphs & Min/Avg/Max Mini-Graphs)
CREATE TABLE IF NOT EXISTS ping_samples (
    time TIMESTAMPTZ NOT NULL,
    target_id INT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    hop_number INT NOT NULL,
    ip_address VARCHAR(64) NOT NULL,
    rtt_ms REAL,                               -- NULL indicates a dropped packet
    packet_loss_pct REAL NOT NULL DEFAULT 0.0
);

-- Convert ping_samples into a TimescaleDB Hypertable partitioned by time
SELECT create_hypertable('ping_samples', 'time', if_not_exists => TRUE);

-- Index for fast per-target, per-hop historical queries
CREATE INDEX IF NOT EXISTS idx_ping_samples_target_hop_time 
    ON ping_samples (target_id, hop_number, time DESC);

-- Automatically drop raw samples older than 90 days so homelab disks never fill up.
-- (The app re-applies this at startup from PINGTRACE_RETENTION_DAYS, and also sets up
-- compression and a 1-minute rollup; see backend/db.py _setup_timeseries.)
SELECT add_retention_policy('ping_samples', INTERVAL '90 days', if_not_exists => TRUE);

-- Seed one default target so the app has immediate data when we build the worker
INSERT INTO targets (host, alias, interval_sec, warn_ms, bad_ms)
VALUES ('1.1.1.1', 'Cloudflare DNS', 1.0, 50.0, 120.0)
ON CONFLICT (host) DO NOTHING;

