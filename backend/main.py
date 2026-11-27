import asyncio
import logging
import math
import os
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import db
from backend.worker import trace_manager

# Timestamped app logs (worker start/stop, mtr failures, supervisor errors)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class TargetCreate(BaseModel):
    host: str = Field(..., min_length=1, max_length=255)
    alias: str | None = Field(default=None, max_length=255)
    interval_sec: float = Field(default=1.0, ge=0.5, le=600.0)
    warn_ms: float = Field(default=100.0, ge=1.0)
    bad_ms: float = Field(default=200.0, ge=1.0)
    fail_threshold: int = Field(default=3, ge=1, le=20)
    recover_threshold: int = Field(default=2, ge=1, le=20)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.started_at = time.time()
    await db.init_pool()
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


@app.get("/health")
async def health():
    """Liveness + data-collection health. Returns 503 when collection looks stuck.

    "degraded" if any active target hasn't recorded a sweep in max(30s, 5x its interval),
    the supervisor loop has stalled, or zombie processes are piling up.
    """
    now = time.time()
    problems: list[str] = []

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
                "seconds_since_last_sweep": age,
                "stale": stale,
                "last_error": trace_manager.last_error.get(tid),
            }
        )
    started_at = getattr(app.state, "started_at", now)
    if now - started_at > 60:  # give workers a minute to start before judging
        stale_hosts = [t["host"] for t in targets_out if t["stale"]]
        if stale_hosts:
            problems.append("no recent data for: " + ", ".join(stale_hosts))

    total_procs, zombies = _process_counts()
    if zombies > 50:
        problems.append(f"{zombies} zombie processes")

    pool = db.pool
    body = {
        "status": "degraded" if problems else "ok",
        "problems": problems,
        "supervisor_seconds_since_ok": sup_age,
        "targets": targets_out,
        "processes": {"total": total_procs, "zombies": zombies},
        "db_pool": None if pool is None else {"size": pool.get_size(), "idle": pool.get_idle_size()},
    }
    return JSONResponse(body, status_code=503 if problems else 200)


@app.get("/api/targets")
async def list_targets():
    p = await db.init_pool()
    rows = await p.fetch("SELECT * FROM targets ORDER BY id ASC")
    return [dict(r) for r in rows]


@app.post("/api/targets", status_code=201)
async def create_target(payload: TargetCreate):
    p = await db.init_pool()
    host = payload.host.strip()
    alias = payload.alias.strip() if payload.alias else None
    try:
        row = await p.fetchrow(
            """
            INSERT INTO targets (host, alias, interval_sec, warn_ms, bad_ms, fail_threshold, recover_threshold)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING *
            """,
            host,
            alias,
            payload.interval_sec,
            payload.warn_ms,
            payload.bad_ms,
            payload.fail_threshold,
            payload.recover_threshold,
        )
        return dict(row)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not add target: {exc}")


class TargetUpdate(BaseModel):
    interval_sec: float | None = Field(default=None, ge=0.5, le=600.0)
    warn_ms: float | None = Field(default=None, ge=1.0)
    bad_ms: float | None = Field(default=None, ge=1.0)


@app.patch("/api/targets/{target_id}")
async def update_target(target_id: int, payload: TargetUpdate):
    p = await db.init_pool()
    row = await p.fetchrow("SELECT * FROM targets WHERE id = $1", target_id)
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
    res = await p.execute("DELETE FROM targets WHERE id = $1", target_id)
    if res == "DELETE 0":
        raise HTTPException(status_code=404, detail="Target not found")
    return {"deleted": target_id}


@app.get("/api/targets/{target_id}/summary")
async def get_target_summary(target_id: int, window_minutes: int = 15):
    """Returns live hop states merged with rolling Min/Avg/Max/Jitter/PL% stats."""
    p = await db.init_pool()
    target = await p.fetchrow("SELECT * FROM targets WHERE id = $1", target_id)
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")

    rows = await p.fetch(
        """
        WITH stats AS (
            SELECT
                hop_number,
                MIN(rtt_ms) AS min_ms,
                AVG(rtt_ms) AS avg_ms,
                MAX(rtt_ms) AS max_ms,
                COALESCE(STDDEV(rtt_ms), 0) AS jitter_ms,
                (COUNT(*) FILTER (WHERE rtt_ms IS NULL)::float / GREATEST(COUNT(*), 1)) * 100.0 AS pl_pct
            FROM ping_samples
            WHERE target_id = $1
              AND time >= NOW() - ($2 || ' minutes')::interval
            GROUP BY hop_number
        )
        SELECT
            hs.hop_number,
            hs.ip_address,
            hs.hostname,
            hs.status,
            hs.last_rtt_ms,
            hs.state_changed_at,
            hs.updated_at,
            s.min_ms,
            s.avg_ms,
            s.max_ms,
            s.jitter_ms,
            COALESCE(s.pl_pct, 0.0) AS pl_pct
        FROM hop_states hs
        LEFT JOIN stats s ON s.hop_number = hs.hop_number
        WHERE hs.target_id = $1
        ORDER BY hs.hop_number ASC
        """,
        target_id,
        str(window_minutes),
    )

    hops = []
    for r in rows:
        item = dict(r)
        # Attach cached reverse DNS if worker resolved it in memory
        cached_dns = trace_manager._dns_cache.get(item["ip_address"])
        if cached_dns and not item["hostname"]:
            item["hostname"] = cached_dns
        hops.append(item)

    return {"target": dict(target), "hops": hops}


@app.get("/api/states")
async def get_all_states():
    """Flat list of all hops across all targets (used by Terminal / NOC watchlist mode)."""
    p = await db.init_pool()
    rows = await p.fetch(
        """
        SELECT hs.*, t.host AS target_host, t.alias AS target_alias
        FROM hop_states hs
        JOIN targets t ON t.id = hs.target_id
        WHERE t.is_active = TRUE
        ORDER BY hs.target_id ASC, hs.hop_number ASC
        """
    )
    results = []
    for r in rows:
        item = dict(r)
        cached_dns = trace_manager._dns_cache.get(item["ip_address"])
        if cached_dns and not item["hostname"]:
            item["hostname"] = cached_dns
        results.append(item)
    return results


# Bucket sizes (seconds) the history endpoint snaps to when sizing by max_points
NICE_BUCKETS_SEC = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 43200, 86400]


@app.get("/api/targets/{target_id}/history")
async def get_target_history(
    target_id: int, window_minutes: int = 15, max_points: int | None = None, dest_only: bool = False
):
    """Returns time-series samples grouped by hop for stacked charts / sparklines.

    max_points caps the number of buckets per hop (e.g. the terminal sparklines only need ~100),
    which keeps the payload and query cost small regardless of how much data is in the window.
    dest_only limits the result to the destination (last) hop, used by the Overview graphs.
    """
    p = await db.init_pool()
    # Dynamically bucket data if viewing > 60 minutes so charts stay snappy
    bucket_sec = 0.5 if window_minutes <= 15 else (1 if window_minutes <= 60 else (10 if window_minutes <= 360 else 60))
    if max_points and max_points > 0:
        # Pick a bucket so the series has at most ~max_points points. The graphs pass their
        # plot width in pixels, so each pixel column shows the real share of probes lost in
        # that slice of time (instead of single 1-sample drops drawn as full-height bars).
        wanted = window_minutes * 60 / max_points
        bucket_sec = next((b for b in NICE_BUCKETS_SEC if b >= wanted), math.ceil(wanted))

    rows = await p.fetch(
        """
        SELECT
            time_bucket(($1 || ' seconds')::interval, time) AS bucket,
            -- dest_only: one series, even if the route moved the destination between hops
            CASE WHEN $4::boolean THEN 0 ELSE hop_number END AS hop_number,
            AVG(rtt_ms) AS rtt_ms,
            (COUNT(*) FILTER (WHERE rtt_ms IS NULL)::float / GREATEST(COUNT(*), 1)) * 100.0 AS pl_pct
        FROM ping_samples
        WHERE target_id = $2
          AND time >= NOW() - ($3 || ' minutes')::interval
          AND (
              NOT $4::boolean
              -- destination samples are flagged when recorded, wherever the path put them
              OR is_dest
              -- rows from before the flag existed: fall back to the current last hop
              OR (is_dest IS NULL AND hop_number = (
                  SELECT MAX(hop_number) FROM hop_states WHERE target_id = $2
              ))
          )
        GROUP BY 1, 2
        ORDER BY 1 ASC, 2 ASC
        """,
        str(bucket_sec),
        target_id,
        str(window_minutes),
        dest_only,
    )

    by_hop: dict[int, dict] = {}
    for r in rows:
        h = r["hop_number"]
        if h not in by_hop:
            by_hop[h] = {"timestamps": [], "rtt": [], "pl": []}
        by_hop[h]["timestamps"].append(round(r["bucket"].timestamp(), 2))
        by_hop[h]["rtt"].append(round(r["rtt_ms"], 2) if r["rtt_ms"] is not None else None)
        by_hop[h]["pl"].append(round(r["pl_pct"], 1))

    # server_time lets the browser anchor the chart X-axis to the server's clock, so a skewed
    # container/VM clock (e.g. podman machine after laptop sleep) can't push all data off-chart.
    body = {
        "target_id": target_id,
        "server_time": time.time(),
        "bucket_sec": bucket_sec,
        "hops": by_hop,
    }
    if dest_only:
        # Series is returned under key 0; report where the destination currently is
        body["dest_hop"] = await p.fetchval(
            "SELECT MAX(hop_number) FROM hop_states WHERE target_id = $1", target_id
        )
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

