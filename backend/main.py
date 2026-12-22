import asyncio
import glob
import hashlib
import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import db, resolve
from backend.worker import trace_manager

# Timestamped app logs (worker start/stop, mtr failures, supervisor errors)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("pingtrace.api")


class TargetCreate(BaseModel):
    host: str = Field(..., min_length=1, max_length=255)
    alias: str | None = Field(default=None, max_length=255)
    interval_sec: float = Field(default=1.0, ge=0.5, le=600.0)
    warn_ms: float = Field(default=100.0, ge=1.0)
    bad_ms: float = Field(default=200.0, ge=1.0)
    fail_threshold: int = Field(default=3, ge=1, le=20)
    recover_threshold: int = Field(default=2, ge=1, le=20)


_purge_tasks: dict[int, asyncio.Task] = {}


def _start_purge(target_id: int) -> None:
    if target_id in _purge_tasks:
        return

    async def run():
        try:
            await db.purge_target(target_id)
        except Exception as exc:
            # The target stays hidden and flagged; the purge is retried on next startup
            logger.error("Deleting target_id=%s failed: %s", target_id, exc)
        finally:
            _purge_tasks.pop(target_id, None)

    _purge_tasks[target_id] = asyncio.create_task(run())


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.started_at = time.time()
    await db.init_pool()
    # Finish deleting any target whose purge was cut short by a restart
    for tid in await db.pending_purges():
        _start_purge(tid)
    await trace_manager.start()
    yield
    await trace_manager.stop()
    await db.close_pool()


app = FastAPI(title="PingTrace", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="frontend"), name="static")


@app.get("/")
async def serve_index():
    return FileResponse("frontend/index.html")


def _process_counts() -> tuple[int, int]:
    """(total processes, zombies) visible in this container."""
    total = zombies = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/status") as f:
                for line in f:
                    if line.startswith("State:"):
                        total += 1
                        if "Z" in line.split()[1]:
                            zombies += 1
                        break
        except OSError:
            pass
    return total, zombies


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    # Some browsers and tools request /favicon.ico directly; serve the PNG version
    return FileResponse("frontend/icons/favicon-32.png", media_type="image/png")


@app.get("/health")
async def health():
    """Liveness + data-collection health.

    503 "degraded" only for app-wide problems: the supervisor loop stalled, zombie
    processes piling up, or *no* target collecting data. A single target with no recent
    data (e.g. a typo'd hostname, or a host that's down) is a per-target issue: it's listed
    under "warnings" with status "warning", but stays HTTP 200 so one bad target doesn't mark
    the whole container unhealthy. "Stale" means no sweep in max(30s, 5x its interval).
    """
    now = time.time()
    problems: list[str] = []
    warnings: list[str] = []

    sup_age = None if trace_manager.supervisor_ok_at is None else round(now - trace_manager.supervisor_ok_at, 1)
    if sup_age is None or sup_age > 30:
        problems.append("supervisor loop stalled")

    targets_out = []
    for tid, t in sorted(trace_manager._targets.items()):
        last_ok = trace_manager.last_ok_at.get(tid)
        age = None if last_ok is None else round(now - last_ok, 1)
        limit = max(30.0, 5 * float(t["interval_sec"]))
        stale = age is None or age > limit
        targets_out.append(
            {
                "id": tid,
                "host": t["host"],
                "interval_sec": t["interval_sec"],
                "resolved_ip": t.get("resolved_ip"),
                "seconds_since_last_sweep": age,
                "stale": stale,
                "last_error": trace_manager.last_error.get(tid),
                "dns_error": trace_manager.dns_error.get(tid),
            }
        )
    started_at = getattr(app.state, "started_at", now)
    # While paused (kill switch) no data is expected, so stale targets aren't a problem
    if not trace_manager.paused and now - started_at > 60:  # give workers a minute to start
        stale_hosts = [t["host"] for t in targets_out if t["stale"]]
        if stale_hosts and len(stale_hosts) == len(targets_out):
            problems.append("no target is collecting data: " + ", ".join(stale_hosts))
        elif stale_hosts:
            warnings.append("no recent data for: " + ", ".join(stale_hosts))
    # A failed DNS re-check isn't fatal (the pinned IP is still traced), but worth showing
    warnings.extend(f"DNS: {msg}" for msg in trace_manager.dns_error.values())

    total_procs, zombies = _process_counts()
    if zombies > 50:
        problems.append(f"{zombies} zombie processes")

    pool = db.pool
    body = {
        "status": (
            "degraded" if problems
            else "paused" if trace_manager.paused
            else "warning" if warnings
            else "ok"
        ),
        "polling_paused": trace_manager.paused,
        "problems": problems,
        "warnings": warnings,
        "supervisor_seconds_since_ok": sup_age,
        "targets": targets_out,
        "processes": {"total": total_procs, "zombies": zombies},
        "db_pool": None if pool is None else {"size": pool.get_size(), "idle": pool.get_idle_size()},
    }
    return JSONResponse(body, status_code=503 if problems else 200)


@app.get("/api/targets")
async def list_targets():
    p = await db.init_pool()
    rows = await p.fetch("SELECT * FROM targets WHERE NOT deleting ORDER BY id ASC")
    return [dict(r) for r in rows]


async def _resolve_new_target(host: str) -> tuple[str | None, list[str] | None]:
    """Resolve a hostname being added: refuses names that don't resolve (so a typo isn't
    added and polled forever) and returns (pin, all addresses) for the sticky pin.
    IP addresses are taken as-is: (None, None). Takes up to resolve.DNS_TIMEOUT_SEC; the UI
    allows 20s for the add request."""
    if resolve.is_ip(host):
        return None, None
    try:
        addrs = await resolve.lookup(host)
    except resolve.ResolveError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return resolve.choose_pin(addrs, None), addrs


@app.post("/api/targets", status_code=201)
async def create_target(payload: TargetCreate):
    p = await db.init_pool()
    host = payload.host.strip()
    alias = payload.alias.strip() if payload.alias else None
    if await p.fetchval("SELECT 1 FROM targets WHERE host = $1 AND deleting", host):
        raise HTTPException(
            status_code=409, detail=f"{host} is still being removed; try again in a minute"
        )
    resolved_ip, resolved_addrs = await _resolve_new_target(host)
    try:
        row = await p.fetchrow(
            """
            INSERT INTO targets (host, alias, interval_sec, warn_ms, bad_ms, fail_threshold,
                                 recover_threshold, resolved_ip, resolved_addrs, resolved_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8::varchar, $9::text[], CASE WHEN $8::varchar IS NULL THEN NULL ELSE NOW() END)
            RETURNING *
            """,
            host,
            alias,
            payload.interval_sec,
            payload.warn_ms,
            payload.bad_ms,
            payload.fail_threshold,
            payload.recover_threshold,
            resolved_ip,
            resolved_addrs,
        )
        return dict(row)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not add target: {exc}")


class PollingUpdate(BaseModel):
    paused: bool


class TargetUpdate(BaseModel):
    interval_sec: float | None = Field(default=None, ge=0.5, le=600.0)
    warn_ms: float | None = Field(default=None, ge=1.0)
    bad_ms: float | None = Field(default=None, ge=1.0)


@app.patch("/api/targets/{target_id}")
async def update_target(target_id: int, payload: TargetUpdate):
    p = await db.init_pool()
    row = await p.fetchrow("SELECT * FROM targets WHERE id = $1 AND NOT deleting", target_id)
    if not row:
        raise HTTPException(status_code=404, detail="Target not found")

    new_interval = payload.interval_sec if payload.interval_sec is not None else row["interval_sec"]
    new_warn = payload.warn_ms if payload.warn_ms is not None else row["warn_ms"]
    new_bad = payload.bad_ms if payload.bad_ms is not None else row["bad_ms"]

    updated = await p.fetchrow(
        """
        UPDATE targets
        SET interval_sec = $1, warn_ms = $2, bad_ms = $3
        WHERE id = $4
        RETURNING *
        """,
        new_interval,
        new_warn,
        new_bad,
        target_id,
    )
    return dict(updated)


@app.delete("/api/targets/{target_id}")
async def delete_target(target_id: int):
    p = await db.init_pool()
    # Flag it (instant): it leaves the UI, and the supervisor stops its worker within a
    # second. The history is deleted in the background (see db.purge_target).
    res = await p.execute("UPDATE targets SET deleting = TRUE WHERE id = $1 AND NOT deleting", target_id)
    if res == "UPDATE 0":
        raise HTTPException(status_code=404, detail="Target not found")
    _start_purge(target_id)
    return {"deleted": target_id}


# --- Time ranges -------------------------------------------------------------------
# Every stats/graph endpoint takes either a live window (window_minutes, ending now) or an
# absolute range (start & end, epoch seconds). Long spans read from the 1-minute rollup.

# Bucket sizes (seconds) graphs snap to
NICE_BUCKETS_SEC = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200,
                    10800, 21600, 43200, 86400, 172800, 604800]
MAX_WINDOW_MINUTES = 60 * 24 * 366 * 5  # 5 years; anything older than retention is just empty
# Use the rollup for stats when the span is at least this long (raw scans get heavy)
ROLLUP_STATS_MIN_SEC = 3600


def resolve_range(window_minutes: float, start: float | None, end: float | None) -> tuple[datetime, datetime]:
    if start is not None or end is not None:
        if start is None or end is None:
            raise HTTPException(status_code=400, detail="Give both start and end (epoch seconds)")
        if end <= start:
            raise HTTPException(status_code=400, detail="end must be after start")
        return (datetime.fromtimestamp(start, timezone.utc), datetime.fromtimestamp(end, timezone.utc))
    if not (0 < window_minutes <= MAX_WINDOW_MINUTES):
        raise HTTPException(status_code=400, detail="window_minutes out of range")
    end_dt = datetime.now(timezone.utc)
    return end_dt - timedelta(minutes=window_minutes), end_dt


def pick_bucket_sec(span_sec: float, max_points: int | None) -> float:
    """Bucket size for a graph: about max_points buckets across the span (the graphs send
    their pixel width), otherwise about 1500, never finer than 0.5s."""
    points = max_points if max_points and max_points > 0 else 1500
    wanted = max(0.5, span_sec / points)
    return next((b for b in NICE_BUCKETS_SEC if b >= wanted), math.ceil(wanted))


@app.get("/api/polling")
async def get_polling():
    """Kill switch state."""
    changed = trace_manager.paused_changed_at
    return {"paused": trace_manager.paused, "changed_at": changed.isoformat() if changed else None}


@app.post("/api/polling")
async def set_polling(payload: PollingUpdate):
    """Kill switch: {"paused": true} stops all pinging (survives restarts); false resumes."""
    await trace_manager.set_paused(payload.paused)
    return await get_polling()


# --- "Restart needed" detection --------------------------------------------------
# The backend code is mounted into the container, but Python only loads it at startup.
# After a `git pull`, the browser gets the new frontend straight away while this process
# keeps running the old backend, which half-works in confusing ways. Fingerprint the
# backend code as loaded, and report when the files on disk no longer match.
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))


def _code_fingerprint() -> str:
    h = hashlib.sha256()
    for path in sorted(glob.glob(os.path.join(BACKEND_DIR, "*.py"))):
        try:
            with open(path, "rb") as f:
                h.update(os.path.basename(path).encode() + b"\0" + f.read())
        except OSError:
            pass
    return h.hexdigest()


CODE_FINGERPRINT_AT_START = _code_fingerprint()
_fingerprint_cache = {"at": 0.0, "value": CODE_FINGERPRINT_AT_START}


def restart_needed() -> bool:
    now = time.time()
    if now - _fingerprint_cache["at"] > 5:  # re-read the files at most every 5s
        _fingerprint_cache.update(at=now, value=_code_fingerprint())
    return _fingerprint_cache["value"] != CODE_FINGERPRINT_AT_START


@app.get("/api/config")
async def get_config():
    return {"retention_days": db.RETENTION_DAYS, "restart_needed": restart_needed()}


def _stats_sql(use_rollup: bool) -> str:
    """Per-hop stats over a range, keyed by router: answering hops by their IP (so a
    router's stats follow it if the route moves it to another position), hops that have
    never answered ("???") by position. $1 target, $2/$3 range start/end."""
    if use_rollup:
        cols = """
                MIN(rtt_min) AS min_ms,
                SUM(rtt_sum) / NULLIF(SUM(rtt_n), 0) AS avg_ms,
                MAX(rtt_max) AS max_ms,
                -- sample std dev from per-minute sums and sums of squares
                COALESCE(SQRT(GREATEST(
                    (SUM(rtt_sumsq) - SUM(rtt_sum) * SUM(rtt_sum) / NULLIF(SUM(rtt_n), 0))
                    / NULLIF(SUM(rtt_n) - 1, 0), 0)), 0) AS jitter_ms,
                (SUM(drops)::float / GREATEST(SUM(n), 1)) * 100.0 AS pl_pct"""
        src = "ping_samples_1m WHERE target_id = $1 AND bucket >= $2 AND bucket < $3"
    else:
        cols = """
                MIN(rtt_ms) AS min_ms,
                AVG(rtt_ms) AS avg_ms,
                MAX(rtt_ms) AS max_ms,
                COALESCE(STDDEV(rtt_ms), 0) AS jitter_ms,
                (COUNT(*) FILTER (WHERE rtt_ms IS NULL)::float / GREATEST(COUNT(*), 1)) * 100.0 AS pl_pct"""
        src = "ping_samples WHERE target_id = $1 AND time >= $2 AND time < $3"
    return f"""
        stats_ip AS (
            SELECT ip_address, {cols}
            FROM {src} AND ip_address <> '???'
            GROUP BY ip_address
        ),
        stats_pos AS (
            SELECT hop_number, {cols}
            FROM {src} AND ip_address = '???'
            GROUP BY hop_number
        )"""


def _row_key(hop_number: int, ip: str, dest_hop: int | None) -> str:
    """Stable identity for a table row / graph series: the destination, a router IP, or
    (for hops that have never answered) a position."""
    if dest_hop is not None and hop_number == dest_hop:
        return "dest"
    return f"pos:{hop_number}" if ip == "???" else f"ip:{ip}"


def _route_info(r) -> dict:
    return {
        "route_changes": r["rc_changes"] or 0,
        "last_route_change": r["rc_last"].isoformat() if r["rc_last"] else None,
        "routers_seen": list(r["rc_routers"] or []),
    }


@app.get("/api/targets/{target_id}/summary")
async def get_target_summary(
    target_id: int, window_minutes: float = 15, start: float | None = None, end: float | None = None
):
    """Current hop states merged with Min/Avg/Max/Jitter/PL% stats over the range, plus
    each hop's lifetime route-change info (how often its router changed, which routers)."""
    p = await db.init_pool()
    target = await p.fetchrow("SELECT * FROM targets WHERE id = $1", target_id)
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    start_dt, end_dt = resolve_range(window_minutes, start, end)
    use_rollup = db.ROLLUP_READY and (end_dt - start_dt).total_seconds() >= ROLLUP_STATS_MIN_SEC

    rows = await p.fetch(
        f"""
        WITH {_stats_sql(use_rollup)}
        SELECT
            hs.hop_number, hs.ip_address, hs.hostname, hs.status, hs.last_rtt_ms,
            hs.state_changed_at, hs.updated_at,
            COALESCE(si.min_ms, sp.min_ms) AS min_ms,
            COALESCE(si.avg_ms, sp.avg_ms) AS avg_ms,
            COALESCE(si.max_ms, sp.max_ms) AS max_ms,
            COALESCE(si.jitter_ms, sp.jitter_ms) AS jitter_ms,
            COALESCE(si.pl_pct, sp.pl_pct, 0.0) AS pl_pct,
            rs.changes AS rc_changes, rs.last_change AS rc_last, rs.routers AS rc_routers
        FROM hop_states hs
        LEFT JOIN stats_ip si ON hs.ip_address <> '???' AND si.ip_address = hs.ip_address
        LEFT JOIN stats_pos sp ON hs.ip_address = '???' AND sp.hop_number = hs.hop_number
        LEFT JOIN hop_route_stats rs ON rs.target_id = hs.target_id AND rs.hop_number = hs.hop_number
        WHERE hs.target_id = $1
        ORDER BY hs.hop_number ASC
        """,
        target_id,
        start_dt,
        end_dt,
    )

    dest_hop = rows[-1]["hop_number"] if rows else None
    hops = []
    for r in rows:
        item = {k: r[k] for k in r.keys() if not k.startswith("rc_")}
        item.update(_route_info(r))
        item["key"] = _row_key(r["hop_number"], r["ip_address"], dest_hop)
        # Attach cached reverse DNS if worker resolved it in memory
        cached_dns = trace_manager._dns_cache.get(item["ip_address"])
        if cached_dns and not item["hostname"]:
            item["hostname"] = cached_dns
        hops.append(item)

    return {"target": dict(target), "hops": hops}


@app.get("/api/states")
async def get_all_states():
    """Flat list of all hops across all targets (used by the NOC watchlist), with each
    row's series key and lifetime route-change info."""
    p = await db.init_pool()
    rows = await p.fetch(
        """
        SELECT hs.*, t.host AS target_host, t.alias AS target_alias,
               MAX(hs.hop_number) OVER (PARTITION BY hs.target_id) AS dest_hop,
               rs.changes AS rc_changes, rs.last_change AS rc_last, rs.routers AS rc_routers
        FROM hop_states hs
        JOIN targets t ON t.id = hs.target_id
        LEFT JOIN hop_route_stats rs ON rs.target_id = hs.target_id AND rs.hop_number = hs.hop_number
        WHERE t.is_active = TRUE AND NOT t.deleting
        ORDER BY hs.target_id ASC, hs.hop_number ASC
        """
    )
    results = []
    for r in rows:
        item = {k: r[k] for k in r.keys() if not k.startswith("rc_") and k != "dest_hop"}
        item.update(_route_info(r))
        item["key"] = _row_key(r["hop_number"], r["ip_address"], r["dest_hop"])
        cached_dns = trace_manager._dns_cache.get(item["ip_address"])
        if cached_dns and not item["hostname"]:
            item["hostname"] = cached_dns
        results.append(item)
    return results


@app.get("/api/targets/{target_id}/history")
async def get_target_history(
    target_id: int,
    window_minutes: float = 15,
    start: float | None = None,
    end: float | None = None,
    max_points: int | None = None,
    dest_only: bool = False,
    by: str = "hop",
):
    """Time-series samples for graphs and sparklines.

    Range: a live window (window_minutes ending now) or an absolute start/end (epoch sec).
    max_points caps buckets per series (graphs pass their pixel width, sparklines ~100).
    Series grouping:
      by=hop (default): "hops" keyed by hop position (legacy).
      by=ip: "series" keyed like table rows: "ip:<router>" (follows a router wherever the
             route puts it), "pos:<n>" for hops that never answered, and "dest" for the
             destination.
             Also "positions": {key: current hop number} for keys in the path now.
      dest_only=true: just the destination, as "hops" key 0, plus dest_hop.
    Always includes "route_changes": [[bucket_time, lowest hop that changed], ...] for
    drawing route-change markers, and "endpoint_changes": [[time, old_ip, new_ip], ...]
    for times the pinned destination IP moved (see backend/resolve.py).
    Buckets of a minute or more are read from the 1-minute rollup.
    """
    if by not in ("hop", "ip"):
        raise HTTPException(status_code=400, detail="by must be 'hop' or 'ip'")
    p = await db.init_pool()
    start_dt, end_dt = resolve_range(window_minutes, start, end)
    span_sec = (end_dt - start_dt).total_seconds()
    bucket_sec = pick_bucket_sec(span_sec, max_points)
    use_rollup = db.ROLLUP_READY and bucket_sec >= 60
    if use_rollup:
        src, tcol = "ping_samples_1m", "bucket"
        rtt = "SUM(rtt_sum) / NULLIF(SUM(rtt_n), 0)"
        pl = "(SUM(drops)::float / GREATEST(SUM(n), 1)) * 100.0"
    else:
        src, tcol = "ping_samples", "time"
        rtt = "AVG(rtt_ms)"
        pl = "(COUNT(*) FILTER (WHERE rtt_ms IS NULL)::float / GREATEST(COUNT(*), 1)) * 100.0"

    # Destination: flagged samples, or (rows from before the flag existed) the current last hop
    dest_filter = """(
              is_dest
              OR (is_dest IS NULL AND hop_number = (
                  SELECT MAX(hop_number) FROM hop_states WHERE target_id = $2
              ))
          )"""

    async def fetch_series(key_expr: str, where_extra: str = "TRUE") -> dict:
        rows = await p.fetch(
            f"""
            SELECT time_bucket(($1 || ' seconds')::interval, {tcol}) AS b, {key_expr} AS k,
                   {rtt} AS rtt_ms, {pl} AS pl_pct
            FROM {src}
            WHERE target_id = $2 AND {tcol} >= $3 AND {tcol} < $4 AND {where_extra}
            GROUP BY 1, 2
            ORDER BY 1, 2
            """,
            str(bucket_sec), target_id, start_dt, end_dt,
        )
        out: dict = {}
        for r in rows:
            series = out.setdefault(r["k"], {"timestamps": [], "rtt": [], "pl": []})
            series["timestamps"].append(round(r["b"].timestamp(), 2))
            series["rtt"].append(round(r["rtt_ms"], 2) if r["rtt_ms"] is not None else None)
            series["pl"].append(round(r["pl_pct"], 1))
        return out

    body = {
        "target_id": target_id,
        # server_time lets the browser anchor live graphs to the server's clock, so a skewed
        # container/VM clock (e.g. podman machine after laptop sleep) can't push data off-chart
        "server_time": time.time(),
        "range_start": start_dt.timestamp(),
        "range_end": end_dt.timestamp(),
        "bucket_sec": bucket_sec,
    }
    if dest_only:
        body["hops"] = await fetch_series("0", dest_filter)
    elif by == "ip":
        series = await fetch_series(
            "CASE WHEN ip_address = '???' THEN 'pos:' || hop_number ELSE 'ip:' || ip_address END"
        )
        dest = await fetch_series("'dest'", dest_filter)
        series.update(dest)
        body["series"] = series
        # Where each series is in the path right now (keys missing here are routers that
        # are no longer in the path)
        states = await p.fetch(
            "SELECT hop_number, ip_address FROM hop_states WHERE target_id = $1 ORDER BY hop_number",
            target_id,
        )
        last = states[-1]["hop_number"] if states else None
        body["positions"] = {_row_key(r["hop_number"], r["ip_address"], last): r["hop_number"] for r in states}
    else:
        body["hops"] = await fetch_series("hop_number")
    if dest_only or by == "ip":
        body["dest_hop"] = await p.fetchval(
            "SELECT MAX(hop_number) FROM hop_states WHERE target_id = $1", target_id
        )

    changes = await p.fetch(
        """
        SELECT time_bucket(($1 || ' seconds')::interval, time) AS b, MIN(hop_number) AS hop
        FROM route_changes
        WHERE target_id = $2 AND time >= $3 AND time < $4
        GROUP BY 1 ORDER BY 1
        """,
        str(bucket_sec), target_id, start_dt, end_dt,
    )
    body["route_changes"] = [[round(r["b"].timestamp(), 2), r["hop"]] for r in changes]
    endpoints = await p.fetch(
        """
        SELECT time, old_ip, new_ip FROM endpoint_changes
        WHERE target_id = $1 AND time >= $2 AND time < $3
        ORDER BY time
        """,
        target_id, start_dt, end_dt,
    )
    body["endpoint_changes"] = [
        [round(r["time"].timestamp(), 2), r["old_ip"], r["new_ip"]] for r in endpoints
    ]
    return body


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket):
    await ws.accept()
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)

    async def on_sweep(payload: dict):
        if not queue.full():
            await queue.put(payload)

    trace_manager.add_listener(on_sweep)
    try:
        while True:
            try:
                data = await asyncio.wait_for(queue.get(), timeout=10)
            except asyncio.TimeoutError:
                # Heartbeat so the browser can detect a dead/half-open socket and reconnect
                data = {"type": "heartbeat"}
            await asyncio.wait_for(ws.send_json(data), timeout=10)
    except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError):
        pass
    finally:
        trace_manager.remove_listener(on_sweep)

