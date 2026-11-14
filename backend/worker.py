import asyncio
import json
import logging
import os
import socket
from datetime import datetime, timezone
from typing import Callable, Awaitable

from backend import db

logger = logging.getLogger("pingtrace.worker")

# Hard ceiling on a single mtr run. If mtr hangs past this, it is killed so it can't pile up.
MTR_TIMEOUT_SEC = float(os.getenv("PINGTRACE_MTR_TIMEOUT", "10"))
MTR_MAX_HOPS = int(os.getenv("PINGTRACE_MAX_HOPS", "30"))


class TraceManager:
    def __init__(self) -> None:
        self._tasks: dict[int, tuple[float, asyncio.Task]] = {}
        self._targets: dict[int, dict] = {}
        self._dns_cache: dict[str, str | None] = {}
        self._dns_inflight: set[str] = set()
        self._bg_tasks: set[asyncio.Task] = set()
        self._listeners: set[Callable[[dict], Awaitable[None]]] = set()
        self._supervisor_task: asyncio.Task | None = None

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
        self._supervisor_task = asyncio.create_task(self._supervise_targets())
        logger.info("TraceManager supervisor started")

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
                targets = await db.get_active_targets()
                active_ids = {t["id"] for t in targets}

                # Stop removed or paused targets
                for tid in list(self._tasks.keys()):
                    if tid not in active_ids:
                        _, task = self._tasks.pop(tid)
                        self._targets.pop(tid, None)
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

    async def _run_mtr(self, host: str, proto_flags: list[str]) -> tuple[int | None, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            "mtr", "--json", "--no-dns", "-c", "1", "-i", "0.1", "-m", str(MTR_MAX_HOPS), *proto_flags, host,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=MTR_TIMEOUT_SEC)
            return proc.returncode, stdout, stderr
        except BaseException:
            # Timeout or cancellation: don't leave an orphaned mtr process running
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            raise

    async def _poll_target(self, target_id: int) -> None:
        """Continuously executes mtr --json for a single target on its configured interval."""
        while True:
            target = self._targets.get(target_id)
            if target is None:
                return
            host = target["host"]
            interval = max(0.5, float(target["interval_sec"]))
            loop_start = asyncio.get_running_loop().time()
            try:
                proto = target.get("protocol") or "icmp"
                proto_flags = ["-u"] if proto == "udp" else (["-T", "-P", "443"] if proto == "tcp" else [])
                returncode, stdout, stderr = await self._run_mtr(host, proto_flags)

                if returncode == 0 and stdout:
                    data = json.loads(stdout.decode("utf-8"))
                    hubs = data.get("report", {}).get("hubs", [])
                    live_hops = await db.record_hop_sweep(target, hubs)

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
                    logger.warning("mtr failed for %s: %s", host, stderr.decode().strip())

            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                logger.warning("mtr timed out for %s after %ss (killed)", host, MTR_TIMEOUT_SEC)
            except Exception as exc:
                logger.error("Error polling %s: %s", host, exc)

            elapsed = asyncio.get_running_loop().time() - loop_start
            await asyncio.sleep(max(0.1, interval - elapsed))


trace_manager = TraceManager()
