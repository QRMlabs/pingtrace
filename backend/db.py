import asyncio
import logging
import os
from datetime import datetime, timezone
import asyncpg

logger = logging.getLogger("pingtrace.db")

# How long raw samples (and the 1-minute rollup) are kept. Minimum 7 days: the rollup's
# refresh policy looks back 3 days, which TimescaleDB requires to be inside retention.
RETENTION_DAYS = max(7, int(os.getenv("PINGTRACE_RETENTION_DAYS", "90")))

# Set once the 1-minute rollup (continuous aggregate) exists; long ranges read from it
ROLLUP_READY = False

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://pingtrace:pingtrace_secret_password@db:5432/pingtrace",
)

pool: asyncpg.Pool | None = None


# Lightweight idempotent migrations for databases created by older versions of init.sql
# (init.sql only runs the very first time the pgdata volume is created).
MIGRATIONS = [
    "ALTER TABLE targets ADD COLUMN IF NOT EXISTS protocol VARCHAR(8) NOT NULL DEFAULT 'icmp'",
    # Marks the destination's sample in each sweep. NULL on rows recorded before this column.
    "ALTER TABLE ping_samples ADD COLUMN IF NOT EXISTS is_dest BOOLEAN",
    # Small key/value store for app-wide settings (e.g. the polling kill switch)
    """CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )""",
]


async def init_pool() -> asyncpg.Pool:
    global pool
    if pool is None:
        pool = await asyncpg.create_pool(
            DATABASE_URL,
            min_size=2,
            max_size=int(os.getenv("PINGTRACE_DB_POOL_SIZE", "10")),
            # Never let a single stuck query hold a pooled connection forever
            command_timeout=15,
        )
        async with pool.acquire() as conn:
            for stmt in MIGRATIONS:
                await conn.execute(stmt)
            try:
                await _setup_timeseries(conn)
            except Exception as exc:
                # Long ranges fall back to raw samples (slower) if this fails
                logger.error("Time-series setup (retention/compression/rollup) failed: %s", exc)
    return pool


async def _setup_timeseries(conn) -> None:
    """Retention, compression and the 1-minute rollup for ping_samples. Idempotent.

    - Retention: keep RETENTION_DAYS (PINGTRACE_RETENTION_DAYS, default 90).
    - Compression: chunks older than 1 day are compressed by TimescaleDB, typically
      to a tenth of their size or less. That's what makes multi-week retention affordable
      at 1-second polling (~1.3M rows per target per day uncompressed).
    - Rollup: ping_samples_1m is a continuous aggregate (per minute, per target, per hop)
      that TimescaleDB keeps up to date. Ranges long enough for minute-or-coarser buckets
      read from it instead of scanning millions of raw rows. Real-time aggregation is on,
      so the newest minutes (not yet materialized) are computed from raw data on the fly.
    """
    global ROLLUP_READY
    days = RETENTION_DAYS

    await conn.execute("SELECT remove_retention_policy('ping_samples', if_exists => TRUE)")
    await conn.execute(f"SELECT add_retention_policy('ping_samples', INTERVAL '{days} days')")
    # Day-sized chunks so compression and retention work at day granularity (new chunks only)
    await conn.execute("SELECT set_chunk_time_interval('ping_samples', INTERVAL '1 day')")

    compressed = await conn.fetchval(
        "SELECT compression_enabled FROM timescaledb_information.hypertables "
        "WHERE hypertable_name = 'ping_samples'"
    )
    if not compressed:
        await conn.execute(
            "ALTER TABLE ping_samples SET (timescaledb.compress, "
            "timescaledb.compress_segmentby = 'target_id, hop_number', "
            "timescaledb.compress_orderby = 'time DESC')"
        )
    await conn.execute(
        "SELECT add_compression_policy('ping_samples', INTERVAL '1 day', if_not_exists => TRUE)"
    )

    rollup_exists = await conn.fetchval(
        "SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'ping_samples_1m'"
    )
    if not rollup_exists:
        await conn.execute(
            """
            CREATE MATERIALIZED VIEW ping_samples_1m
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT
                time_bucket(INTERVAL '1 minute', time) AS bucket,
                target_id,
                hop_number,
                is_dest,
                COUNT(*) AS n,
                SUM(CASE WHEN rtt_ms IS NULL THEN 1 ELSE 0 END) AS drops,
                COUNT(rtt_ms) AS rtt_n,
                SUM(rtt_ms) AS rtt_sum,
                SUM(rtt_ms * rtt_ms) AS rtt_sumsq,
                MIN(rtt_ms) AS rtt_min,
                MAX(rtt_ms) AS rtt_max
            FROM ping_samples
            GROUP BY 1, 2, 3, 4
            WITH NO DATA
            """
        )
        await conn.execute(
            "SELECT add_continuous_aggregate_policy('ping_samples_1m', "
            "start_offset => INTERVAL '3 days', end_offset => INTERVAL '2 minutes', "
            "schedule_interval => INTERVAL '1 minute')"
        )
        # Materialize existing history in the background (can take a while on a big
        # database). Until it finishes, real-time aggregation covers it from raw data.
        asyncio.get_running_loop().create_task(_backfill_rollup())
    await conn.execute("SELECT remove_retention_policy('ping_samples_1m', if_exists => TRUE)")
    await conn.execute(f"SELECT add_retention_policy('ping_samples_1m', INTERVAL '{days} days')")
    ROLLUP_READY = True
    logger.info("Time-series ready: retention %s days, compression after 1 day, 1-minute rollup", days)


async def _backfill_rollup() -> None:
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        try:
            logger.info("Backfilling 1-minute rollup from existing history...")
            await conn.execute(
                "CALL refresh_continuous_aggregate('ping_samples_1m', NULL, NOW() - INTERVAL '2 minutes')",
                timeout=None,
            )
            logger.info("1-minute rollup backfill complete")
        finally:
            await conn.close()
    except Exception as exc:
        logger.error("Rollup backfill failed (graphs still work, just slower): %s", exc)


async def close_pool() -> None:
    global pool
    if pool is not None:
        await pool.close()
        pool = None


async def get_setting(key: str) -> tuple[str | None, datetime | None]:
    """(value, updated_at) for an app setting, or (None, None) if it was never set."""
    p = await init_pool()
    row = await p.fetchrow("SELECT value, updated_at FROM app_settings WHERE key = $1", key)
    return (row["value"], row["updated_at"]) if row else (None, None)


async def set_setting(key: str, value: str) -> datetime:
    p = await init_pool()
    return await p.fetchval(
        """
        INSERT INTO app_settings (key, value, updated_at) VALUES ($1, $2, NOW())
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
        RETURNING updated_at
        """,
        key,
        value,
    )


async def get_active_targets() -> list[dict]:
    p = await init_pool()
    rows = await p.fetch(
        """
        SELECT id, host, alias, protocol, interval_sec, warn_ms, bad_ms,
               fail_threshold, recover_threshold
        FROM targets
        WHERE is_active = TRUE
        ORDER BY id ASC
        """
    )
    return [dict(r) for r in rows]


async def record_hop_sweep(target: dict, hubs: list[dict]) -> list[dict]:
    """
    Processes one mtr sweep for a target:
    1. Applies hysteresis rules per hop to update hop_states and state_changed_at.
    2. Inserts raw latency/loss rows into ping_samples.
    3. Returns the enriched live hop list for WebSocket broadcasting.
    """
    p = await init_pool()
    now = datetime.now(timezone.utc)
    target_id = target["id"]
    fail_thresh = target["fail_threshold"]
    recover_thresh = target["recover_threshold"]

    live_hops = []

    async with p.acquire(timeout=10) as conn:
        async with conn.transaction():
            hubs, dest_hop = await _complete_sweep(conn, target_id, hubs)
            for hub in hubs:
                hop_num = int(hub["count"])
                ip_addr = hub.get("host", "???")
                loss_pct = float(hub.get("Loss%", 100.0))
                is_drop = loss_pct >= 100.0 or ip_addr == "???"
                rtt_ms = None if is_drop else float(hub.get("Last", 0.0))

                # Fetch existing state to calculate hysteresis transitions
                prev = await conn.fetchrow(
                    """
                    SELECT status, consecutive_fails, consecutive_ok, state_changed_at, hostname
                    FROM hop_states
                    WHERE target_id = $1 AND hop_number = $2
                    """,
                    target_id,
                    hop_num,
                )

                if prev is None:
                    status = "DOWN" if is_drop else "UP"
                    consec_fails = 1 if is_drop else 0
                    consec_ok = 0 if is_drop else 1
                    changed_at = now
                    hostname = None
                else:
                    status = prev["status"]
                    consec_fails = prev["consecutive_fails"]
                    consec_ok = prev["consecutive_ok"]
                    changed_at = prev["state_changed_at"]
                    hostname = prev["hostname"]

                    if is_drop:
                        consec_fails += 1
                        consec_ok = 0
                        if status == "UP" and consec_fails >= fail_thresh:
                            status = "DOWN"
                            changed_at = now
                    else:
                        consec_ok += 1
                        consec_fails = 0
                        if status == "DOWN" and consec_ok >= recover_thresh:
                            status = "UP"
                            changed_at = now

                # Upsert live state
                await conn.execute(
                    """
                    INSERT INTO hop_states (
                        target_id, hop_number, ip_address, hostname, status,
                        consecutive_fails, consecutive_ok, last_rtt_ms,
                        state_changed_at, updated_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                    ON CONFLICT (target_id, hop_number) DO UPDATE SET
                        ip_address = EXCLUDED.ip_address,
                        status = EXCLUDED.status,
                        consecutive_fails = EXCLUDED.consecutive_fails,
                        consecutive_ok = EXCLUDED.consecutive_ok,
                        last_rtt_ms = EXCLUDED.last_rtt_ms,
                        state_changed_at = EXCLUDED.state_changed_at,
                        updated_at = EXCLUDED.updated_at
                    """,
                    target_id,
                    hop_num,
                    ip_addr,
                    hostname,
                    status,
                    consec_fails,
                    consec_ok,
                    rtt_ms,
                    changed_at,
                    now,
                )

                # Insert time-series sample
                await conn.execute(
                    """
                    INSERT INTO ping_samples
                        (time, target_id, hop_number, ip_address, rtt_ms, packet_loss_pct, is_dest)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    """,
                    now,
                    target_id,
                    hop_num,
                    ip_addr,
                    rtt_ms,
                    loss_pct,
                    hop_num == dest_hop,
                )

                live_hops.append(
                    {
                        "hop_number": hop_num,
                        "ip_address": ip_addr,
                        "hostname": hostname,
                        "status": status,
                        "last_rtt_ms": rtt_ms,
                        "packet_loss_pct": loss_pct,
                        "state_changed_at": changed_at.isoformat(),
                    }
                )

            # Remove trailing hops only if the path really got shorter (see _complete_sweep)
            if dest_hop > 0:
                await conn.execute(
                    "DELETE FROM hop_states WHERE target_id = $1 AND hop_number > $2",
                    target_id,
                    dest_hop,
                )

    return live_hops


async def _complete_sweep(conn, target_id: int, hubs: list[dict]) -> tuple[list[dict], int]:
    """Fill in hops mtr left out of a truncated report, and work out the destination hop.

    mtr stops reporting at the first unanswered hop after the last hop that replied. So if
    the destination doesn't answer (and nothing just before it does either), hops between
    the cut-off and the destination are simply missing from the report, e.g. during an
    outage you get hops 1-2 plus "3:???" for a 14-hop path. Recording only what mtr reports
    would leave the destination with no sample at all (outages invisible on its graph) and
    make the path look shorter.

    Rules:
    - Last reported hop answered: that's where the path ends now (it may have changed).
    - Last reported hop is "???" and we know the path is longer: record the missing hops,
      up to the known destination, as unanswered (drops).

    Returns (hubs including any filled-in drops, destination hop number).
    """
    if not hubs:
        return hubs, 0
    reported_max = max(int(h["count"]) for h in hubs)
    last = max(hubs, key=lambda h: int(h["count"]))
    if last.get("host", "???") != "???":
        return hubs, reported_max

    known_max = await conn.fetchval(
        "SELECT MAX(hop_number) FROM hop_states WHERE target_id = $1", target_id
    )
    if not known_max or known_max <= reported_max:
        return hubs, reported_max

    filled = list(hubs) + [
        {"count": n, "host": "???", "Loss%": 100.0} for n in range(reported_max + 1, known_max + 1)
    ]
    return filled, known_max

