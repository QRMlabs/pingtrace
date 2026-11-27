import asyncio
import json
import logging
import os
import signal
import socket
import time
from datetime import datetime, timezone
from typing import Callable, Awaitable

from backend import db

logger = logging.getLogger("pingtrace.worker")

# Hard ceiling on a single mtr run. If mtr hangs past this, it is killed so it can't pile up.
MTR_TIMEOUT_SEC = float(os.getenv("PINGTRACE_MTR_TIMEOUT", "10"))
MTR_MAX_HOPS = int(os.getenv("PINGTRACE_MAX_HOPS", "30"))

# mtr waits a "grace time" after its last probe for late replies (default 5s). With one
# probe round per run (-c 1), that wait dominated every run (~5.2s), so every target really
# updated about every 5s whatever its interval. We scale the grace time to the interval,
# leaving MTR_HEADROOM_SEC for sending probes + saving results, so each run fits in its slot.
# Trade-off: a reply slower than the grace time counts as a drop for that sample.
MTR_MAX_GRACE_SEC = 5.0
MTR_MIN_GRACE_SEC = 0.2
MTR_HEADROOM_SEC = 0.3


def grace_time_for(interval: float) -> float:
    return round(min(MTR_MAX_GRACE_SEC, max(MTR_MIN_GRACE_SEC, interval - MTR_HEADROOM_SEC)), 2)


class TraceManager:
    def __init__(self) -> None:
        self._tasks: dict[int, tuple[float, asyncio.Task]] = {}
        self._targets: dict[int, dict] = {}
        self._dns_cache: dict[str, str | None] = {}
        self._dns_inflight: set[str] = set()
        self._bg_tasks: set[asyncio.Task] = set()
        self._listeners: set[Callable[[dict], Awaitable[None]]] = set()
        self._supervisor_task: asyncio.Task | None = None
        # Health bookkeeping (exposed via /health)
        self.last_ok_at: dict[int, float] = {}  # target_id -> time.time() of last recorded sweep
        self.last_error: dict[int, str] = {}  # target_id -> most recent failure message
        self.supervisor_ok_at: float | None = None
        # Kill switch: when paused, no mtr runs at all. Saved in the DB so it survives
        # page reloads and container restarts.
        self.paused = False
        self.paused_changed_at: datetime | None = None

    def add_listener(self, callback: Callable[[dict], Awaitable[None]]) -> None:
        self._listeners.add(callback)

    def remove_listener(self, callback: Callable[[dict], Awaitable[None]]) -> None:
        self._listeners.discard(callback)

    async def _broadcast(self, payload: dict) -> None:
        for listener in list(self._listeners):
            try:
                await listener(payload)
            except Exception as exc:
                logger.debug("WebSocket listener error: %s", exc)

    async def start(self) -> None:
        value, changed_at = await db.get_setting("polling_paused")
        self.paused = value == "true"
        self.paused_changed_at = changed_at
        if self.paused:
            logger.warning("Polling is PAUSED (kill switch); no targets will be pinged until resumed")
        self._supervisor_task = asyncio.create_task(self._supervise_targets())
        logger.info("TraceManager supervisor started")

    async def set_paused(self, paused: bool) -> None:
        """Kill switch. Pausing stops every worker immediately (killing any running mtr)."""
        self.paused_changed_at = await db.set_setting("polling_paused", "true" if paused else "false")
        self.paused = paused
        if paused:
            self._stop_all_workers()
            logger.warning("Polling PAUSED via kill switch")
        else:
            logger.info("Polling RESUMED via kill switch")
        await self._broadcast({"type": "polling", "paused": paused})

    def _stop_all_workers(self) -> None:
        for tid, (_, task) in list(self._tasks.items()):
            task.cancel()  # cancellation kills the running mtr's whole process group
        self._tasks.clear()
        self.last_ok_at.clear()
        self.last_error.clear()

    async def stop(self) -> None:
        if self._supervisor_task:
            self._supervisor_task.cancel()
        for _, task in self._tasks.values():
            task.cancel()
        self._tasks.clear()

    async def _supervise_targets(self) -> None:
        """Syncs running worker loops with active targets in PostgreSQL every second."""
        while True:
            try:
                targets = await asyncio.wait_for(db.get_active_targets(), timeout=10)
                self.supervisor_ok_at = time.time()
                # Keep target settings current even while paused (used by /health)
                self._targets = {t["id"]: t for t in targets}
                if self.paused:
                    if self._tasks:
                        self._stop_all_workers()
                    await asyncio.sleep(1)
                    continue
                active_ids = {t["id"] for t in targets}

                # Stop removed or paused targets
                for tid in list(self._tasks.keys()):
                    if tid not in active_ids:
                        _, task = self._tasks.pop(tid)
                        self.last_ok_at.pop(tid, None)
                        self.last_error.pop(tid, None)
                        task.cancel()
                        logger.info("Stopped worker for target_id=%s", tid)

                # Start newly added targets or restart if interval changed / worker died
                for target in targets:
                    tid = target["id"]
                    # Keep latest settings (warn/bad/thresholds) visible to the running loop
                    self._targets[tid] = target
                    interval = float(target["interval_sec"])
                    existing = self._tasks.get(tid)
                    if existing is None or existing[1].done() or existing[0] != interval:
                        if existing is not None:
                            existing[1].cancel()
                        task = asyncio.create_task(self._poll_target(tid))
                        self._tasks[tid] = (interval, task)
                        logger.info("Started worker for %s (id=%s, interval=%ss)", target["host"], tid, interval)

            except Exception as exc:
                logger.error("Supervisor loop error: %s", exc)

            await asyncio.sleep(1)

    def _spawn_bg(self, coro) -> None:
        # Hold a reference so background tasks aren't garbage-collected mid-flight
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _resolve_hostname(self, ip_addr: str) -> None:
        if ip_addr in ("???", "") or ip_addr in self._dns_cache or ip_addr in self._dns_inflight:
            return
        self._dns_inflight.add(ip_addr)
        loop = asyncio.get_running_loop()
        try:
            host, _, _ = await asyncio.wait_for(
                loop.run_in_executor(None, socket.gethostbyaddr, ip_addr),
                timeout=1.5,
            )
            self._dns_cache[ip_addr] = host
        except Exception:
            self._dns_cache[ip_addr] = None
        finally:
            self._dns_inflight.discard(ip_addr)

    async def _run_mtr(
        self, host: str, proto_flags: list[str], grace_sec: float
    ) -> tuple[int | None, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            "mtr", "--json", "--no-dns", "-c", "1", "-i", "0.1", "-G", str(grace_sec),
            "-m", str(MTR_MAX_HOPS), *proto_flags, host,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Own process group, so a timeout can kill mtr *and* its helpers together
            start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=MTR_TIMEOUT_SEC)
            return proc.returncode, stdout, stderr
        except BaseException:
            # Timeout or cancellation: kill mtr and its helpers (mtr-packet, forked child)
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
            raise

    async def _poll_target(self, target_id: int) -> None:
        """Runs mtr --json for a single target at a fixed rate: one run starts every interval.

        Scheduling against fixed start times (instead of "sleep interval after each run")
        keeps updates on a steady beat, so the UI's countdown and graphs line up with the
        configured interval.
        """
        loop = asyncio.get_running_loop()
        next_start = loop.time()
        while True:
            target = self._targets.get(target_id)
            if target is None:
                return
            host = target["host"]
            interval = max(0.5, float(target["interval_sec"]))
            try:
                proto = target.get("protocol") or "icmp"
                proto_flags = ["-u"] if proto == "udp" else (["-T", "-P", "443"] if proto == "tcp" else [])
                returncode, stdout, stderr = await self._run_mtr(host, proto_flags, grace_time_for(interval))

                if returncode == 0 and stdout:
                    data = json.loads(stdout.decode("utf-8"))
                    hubs = data.get("report", {}).get("hubs", [])
                    live_hops = await db.record_hop_sweep(target, hubs)
                    self.last_ok_at[target_id] = time.time()
                    self.last_error.pop(target_id, None)

                    # Attach cached reverse DNS names without blocking the ping loop
                    for hop in live_hops:
                        ip = hop["ip_address"]
                        if ip in self._dns_cache:
                            hop["hostname"] = self._dns_cache[ip]
                        else:
                            self._spawn_bg(self._resolve_hostname(ip))

                    await self._broadcast(
                        {
                            "type": "sweep",
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "target_id": target_id,
                            "host": host,
                            "hops": live_hops,
                        }
                    )
                else:
                    msg = stderr.decode().strip() or f"mtr exited with code {returncode}"
                    self.last_error[target_id] = msg
                    logger.warning("mtr failed for %s: %s", host, msg)

            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                self.last_error[target_id] = f"mtr timed out after {MTR_TIMEOUT_SEC}s"
                logger.warning("mtr timed out for %s after %ss (killed)", host, MTR_TIMEOUT_SEC)
            except Exception as exc:
                self.last_error[target_id] = str(exc)
                logger.error("Error polling %s: %s", host, exc)

            next_start += interval
            now = loop.time()
            if next_start < now:
                # Fell behind (slow run or DB); skip missed slots instead of bursting to catch up
                next_start = now
            await asyncio.sleep(next_start - now)


trace_manager = TraceManager()
