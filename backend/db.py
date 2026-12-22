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
    # Set when a target is removed: it disappears from the UI and stops being polled at once,
    # while its (possibly very large) history is deleted in the background. See purge_target.
    "ALTER TABLE targets ADD COLUMN IF NOT EXISTS deleting BOOLEAN NOT NULL DEFAULT FALSE",
    # Marks the destination's sample in each sweep. NULL on rows recorded before this column.
    "ALTER TABLE ping_samples ADD COLUMN IF NOT EXISTS is_dest BOOLEAN",
    # Route changes: one row each time the router answering at a hop position changes.
    # Kept as long as ping history (retention policy set in _setup_timeseries); used for
    # the route-change markers on graphs.
    """CREATE TABLE IF NOT EXISTS route_changes (
        time TIMESTAMPTZ NOT NULL,
        target_id INT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
        hop_number INT NOT NULL,
        old_ip VARCHAR(64),
        new_ip VARCHAR(64) NOT NULL
    )""",
    "SELECT create_hypertable('route_changes', 'time', if_not_exists => TRUE)",
    "CREATE INDEX IF NOT EXISTS idx_route_changes_target_time ON route_changes (target_id, time DESC)",
    # Lifetime route-change summary per hop position (never expires): how many changes,
    # when the last one was, and which routers have answered there. Drives the colored
    # IPs in the tables.
    """CREATE TABLE IF NOT EXISTS hop_route_stats (
        target_id INT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
        hop_number INT NOT NULL,
        changes INT NOT NULL DEFAULT 0,
        last_change TIMESTAMPTZ,
        routers TEXT[] NOT NULL DEFAULT '{}',
        PRIMARY KEY (target_id, hop_number)
    )""",
    # Sticky DNS pin (see backend/resolve.py): the IP mtr traces for a hostname target, the
    # full answer from the last lookup, and when that was. NULL for IP-address targets.
    "ALTER TABLE targets ADD COLUMN IF NOT EXISTS resolved_ip VARCHAR(64)",
    "ALTER TABLE targets ADD COLUMN IF NOT EXISTS resolved_addrs TEXT[]",
    "ALTER TABLE targets ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ",
    # Endpoint changes: the pinned IP moved because DNS stopped returning it. Kept apart
    # from route_changes so "route changed" means routing, not DNS. Graph markers.
    """CREATE TABLE IF NOT EXISTS endpoint_changes (
        time TIMESTAMPTZ NOT NULL,
        target_id INT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
        old_ip VARCHAR(64),
        new_ip VARCHAR(64) NOT NULL
    )""",
    "SELECT create_hypertable('endpoint_changes', 'time', if_not_exists => TRUE)",
    "CREATE INDEX IF NOT EXISTS idx_endpoint_changes_target_time ON endpoint_changes (target_id, time DESC)",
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
    if rollup_exists:
        # Older versions of the rollup didn't group by router IP; rebuild it if so
        has_ip = await conn.fetchval(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'ping_samples_1m' AND column_name = 'ip_address'"
        )
        if not has_ip:
            logger.info("Rebuilding 1-minute rollup to include router IPs")
            await conn.execute("DROP MATERIALIZED VIEW ping_samples_1m")
            rollup_exists = None
    if not rollup_exists:
        await conn.execute(
            """
            CREATE MATERIALIZED VIEW ping_samples_1m
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT
                time_bucket(INTERVAL '1 minute', time) AS bucket,
                target_id,
                hop_number,
                ip_address,
                is_dest,
                COUNT(*) AS n,
                SUM(CASE WHEN rtt_ms IS NULL THEN 1 ELSE 0 END) AS drops,
                COUNT(rtt_ms) AS rtt_n,
                SUM(rtt_ms) AS rtt_sum,
                SUM(rtt_ms * rtt_ms) AS rtt_sumsq,
                MIN(rtt_ms) AS rtt_min,
                MAX(rtt_ms) AS rtt_max
            FROM ping_samples
            GROUP BY 1, 2, 3, 4, 5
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
    await conn.execute("SELECT remove_retention_policy('route_changes', if_exists => TRUE)")
    await conn.execute(f"SELECT add_retention_policy('route_changes', INTERVAL '{days} days')")
    await conn.execute("SELECT remove_retention_policy('endpoint_changes', if_exists => TRUE)")
    await conn.execute(f"SELECT add_retention_policy('endpoint_changes', INTERVAL '{days} days')")
    ROLLUP_READY = True

    # One-time: derive route changes from history recorded before they were tracked
    done = await conn.fetchval("SELECT value FROM app_settings WHERE key = 'route_changes_backfilled'")
    if done != "true":
        asyncio.get_running_loop().create_task(_backfill_route_changes())
    logger.info("Time-series ready: retention %s days, compression after 1 day, 1-minute rollup", days)


async def _backfill_route_changes() -> None:
    """Fill route_changes / hop_route_stats from existing ping history, once.

    A route change is a different router answering at a hop position than the previous
    answer there. Runs in the background; can take a while on a large database.
    """
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        try:
            logger.info("Backfilling route changes from existing history...")
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO route_changes (time, target_id, hop_number, old_ip, new_ip)
                    SELECT time, target_id, hop_number, prev_ip, ip_address
                    FROM (
                        SELECT time, target_id, hop_number, ip_address,
                               LAG(ip_address) OVER (PARTITION BY target_id, hop_number ORDER BY time) AS prev_ip
                        FROM ping_samples
                        WHERE ip_address <> '???'
                    ) x
                    WHERE prev_ip IS NOT NULL AND prev_ip <> ip_address
                      AND time < (SELECT COALESCE(MIN(time), 'infinity') FROM route_changes)
                    """,
                    timeout=None,
                )
                await conn.execute(
                    """
                    INSERT INTO hop_route_stats (target_id, hop_number, changes, last_change, routers)
                    SELECT target_id, hop_number, COUNT(*), MAX(time),
                           (SELECT COALESCE(array_agg(r), '{}') FROM (
                                SELECT DISTINCT unnest(array_agg(old_ip) || array_agg(new_ip)) AS r LIMIT 16
                           ) d)
                    FROM route_changes
                    GROUP BY target_id, hop_number
                    ON CONFLICT (target_id, hop_number) DO UPDATE SET
                        changes = EXCLUDED.changes,
                        last_change = EXCLUDED.last_change,
                        routers = EXCLUDED.routers
                    """,
                    timeout=None,
                )
                await conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES ('route_changes_backfilled', 'true') "
                    "ON CONFLICT (key) DO UPDATE SET value = 'true', updated_at = NOW()"
                )
            logger.info("Route change backfill complete")
        finally:
            await conn.close()
    except Exception as exc:
        logger.error("Route change backfill failed (new changes are still tracked): %s", exc)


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
               fail_threshold, recover_threshold, resolved_ip, resolved_addrs, resolved_at
        FROM targets
        WHERE is_active = TRUE AND NOT deleting
        ORDER BY id ASC
        """
    )
    return [dict(r) for r in rows]


# Deleting a target's history can take minutes: months of 1-second samples, much of it in
# compressed chunks. Doing it in the DELETE request (as one ON DELETE CASCADE) ran into the
# pool's 15s command_timeout, which rolled it back, so the target never went away and kept
# being polled. Instead the request only flags the target, and this does the slow part.
PURGE_TIMEOUT = 3600  # seconds per statement


async def purge_target(target_id: int) -> None:
    """Delete a target flagged `deleting`, and all its data. Safe to re-run after a crash."""
    p = await init_pool()
    async with p.acquire(timeout=30) as conn:
        # Deleting from compressed chunks decompresses rows; don't let TimescaleDB's
        # per-transaction safety limit abort a big purge (session setting, reset on release)
        await conn.execute("SET timescaledb.max_tuples_decompressed_per_dml_transaction = 0")
        for table in ("ping_samples", "route_changes", "endpoint_changes", "hop_route_stats", "hop_states"):
            await conn.execute(f"DELETE FROM {table} WHERE target_id = $1", target_id, timeout=PURGE_TIMEOUT)
        # Anything a sweep still in flight wrote meanwhile goes with the cascade here
        await conn.execute(
            "DELETE FROM targets WHERE id = $1 AND deleting", target_id, timeout=PURGE_TIMEOUT
        )
    logger.info("Deleted target_id=%s and its history", target_id)


async def save_resolution(target_id: int, ip: str, addrs: list[str], old_ip: str | None) -> None:
    """Store a DNS lookup's result for a target; if the pin moved, log an endpoint change."""
    p = await init_pool()
    async with p.acquire(timeout=10) as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE targets SET resolved_ip = $2, resolved_addrs = $3, resolved_at = NOW() WHERE id = $1",
                target_id, ip, addrs,
            )
            if old_ip and old_ip != ip:
                await conn.execute(
                    "INSERT INTO endpoint_changes (time, target_id, old_ip, new_ip) VALUES (NOW(), $1, $2, $3)",
                    target_id, old_ip, ip,
                )
                # The old endpoint isn't in the path anymore. If the new one sits at a
                # different hop, unanswered probes at the old position would keep being
                # credited to it (see hop identity), leaving a ghost row; forget it.
                await conn.execute(
                    "UPDATE hop_states SET ip_address = '???', hostname = NULL "
                    "WHERE target_id = $1 AND ip_address = $2",
                    target_id, old_ip,
                )


async def pending_purges() -> list[int]:
    """Targets whose deletion was interrupted (e.g. by a restart)."""
    p = await init_pool()
    return [r["id"] for r in await p.fetch("SELECT id FROM targets WHERE deleting")]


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
                    SELECT status, consecutive_fails, consecutive_ok, state_changed_at, hostname,
                           ip_address
                    FROM hop_states
                    WHERE target_id = $1 AND hop_number = $2
                    """,
                    target_id,
                    hop_num,
                )
                prev_ip = prev["ip_address"] if prev and prev["ip_address"] != "???" else None

                # Router identity: an unanswered probe is attributed to the router last seen
                # answering at this position, so per-router loss stays visible and the table
                # keeps showing its IP (with DROP) instead of flickering to "???". Positions
                # that have never answered stay "???".
                if is_drop:
                    ip_addr = prev_ip or "???"
                elif prev_ip and prev_ip != ip_addr:
                    # At the destination, a switch to the newly pinned IP is an endpoint
                    # change (already logged in endpoint_changes), not a route change
                    repinned = hop_num == dest_hop and await conn.fetchval(
                        "SELECT 1 FROM endpoint_changes WHERE target_id = $1 AND old_ip = $2 AND new_ip = $3 LIMIT 1",
                        target_id, prev_ip, ip_addr,
                    )
                    if not repinned:
                        await _record_route_change(conn, now, target_id, hop_num, prev_ip, ip_addr)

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
                    # A different router at this position: the old hostname doesn't apply
                    hostname = prev["hostname"] if prev["ip_address"] == ip_addr else None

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
                        hostname = EXCLUDED.hostname,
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
                        "responded": not is_drop,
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


async def _record_route_change(conn, now, target_id: int, hop: int, old_ip: str, new_ip: str) -> None:
    """A different router answered at this hop position than last time."""
    await conn.execute(
        "INSERT INTO route_changes (time, target_id, hop_number, old_ip, new_ip) VALUES ($1, $2, $3, $4, $5)",
        now, target_id, hop, old_ip, new_ip,
    )
    await conn.execute(
        """
        INSERT INTO hop_route_stats (target_id, hop_number, changes, last_change, routers)
        VALUES ($1, $2, 1, $3, ARRAY[$4, $5]::text[])
        ON CONFLICT (target_id, hop_number) DO UPDATE SET
            changes = hop_route_stats.changes + 1,
            last_change = EXCLUDED.last_change,
            -- remember up to 16 distinct routers seen at this position
            routers = (
                SELECT COALESCE(array_agg(r), '{}') FROM (
                    SELECT DISTINCT unnest(hop_route_stats.routers || EXCLUDED.routers) AS r LIMIT 16
                ) d
            )
        """,
        target_id, hop, now, old_ip, new_ip,
    )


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

