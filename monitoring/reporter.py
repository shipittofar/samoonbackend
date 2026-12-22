"""What a web instance says about itself.

Requests are counted in memory (a few additions per request, no I/O). A
background thread hands the counts to Redis every FLUSH_SECONDS together with
a heartbeat. When Redis is away the counts are dropped: monitoring must never
slow down or break the site.

Only runs where MONITOR_INSTANCE is set (the web containers).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from django.conf import settings

logger = logging.getLogger(__name__)

FLUSH_SECONDS = 15
SLOW_MS = 1000
HEARTBEAT_KEY = "monitoring:heartbeat:{}"
HEARTBEAT_TTL = 7 * 24 * 3600  # long: "last seen" stays readable for a dead instance
COUNTS_KEY = "monitoring:counts"
COUNTS_KEEP = 5000  # reports waiting for the collector (about 10 hours)
UNMATCHED = "(no such address)"


def redis_connection():
    from django_redis import get_redis_connection

    return get_redis_connection("default")


class Counters:
    def __init__(self):
        self._lock = threading.Lock()
        self._minutes: dict[int, list[int]] = {}
        self._routes: dict[tuple[int, str, str], list[int]] = {}

    def add(self, *, method: str, route: str, status: int, ms: float, now: float | None = None) -> None:
        now = time.time() if now is None else now
        minute, hour = int(now // 60) * 60, int(now // 3600) * 3600
        error, took = int(status >= 500), int(round(ms))
        with self._lock:
            m = self._minutes.setdefault(minute, [0, 0, 0, 0])
            m[0] += 1
            m[1] += error
            m[2] += int(took > SLOW_MS)
            m[3] += took
            r = self._routes.setdefault((hour, method[:10], route[:200]), [0, 0, 0, 0])
            r[0] += 1
            r[1] += error
            r[2] += took
            r[3] = max(r[3], took)

    def take(self) -> dict | None:
        """Everything counted since the last call, or None."""
        with self._lock:
            minutes, self._minutes = self._minutes, {}
            routes, self._routes = self._routes, {}
        if not minutes:
            return None
        return {
            "minutes": [[at, *v] for at, v in minutes.items()],
            "routes": [[*key, *v] for key, v in routes.items()],
        }


counters = Counters()


class Sockets:
    """Open WebSocket connections of this instance (ASGI wrapper)."""

    def __init__(self):
        self.open = 0  # only touched from the event loop

    def wrap(self, app):
        async def counted(scope, receive, send):
            self.open += 1
            try:
                await app(scope, receive, send)
            finally:
                self.open -= 1

        return counted


sockets = Sockets()


def process_memory() -> int | None:
    """Memory this process really uses, in bytes (Linux)."""
    try:
        with open("/proc/self/statm") as fh:
            return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError, IndexError):
        return None


class Reporter:
    def __init__(self, instance: str):
        self.instance = instance
        self.started_at = time.time()
        self._cpu = (time.monotonic(), time.process_time())

    def _cpu_percent(self) -> float:
        """Share of ONE core since the last call (one process cannot use much more)."""
        wall, cpu = time.monotonic(), time.process_time()
        before_wall, before_cpu = self._cpu
        self._cpu = (wall, cpu)
        return round(100 * (cpu - before_cpu) / max(wall - before_wall, 0.001), 1)

    def report(self) -> None:
        counts = counters.take()
        beat = {
            "at": time.time(),
            "startedAt": self.started_at,
            "version": settings.APP_VERSION,
            "cpuPercent": self._cpu_percent(),
            "memory": process_memory(),
            "websockets": sockets.open,
        }
        pipe = redis_connection().pipeline()
        pipe.set(HEARTBEAT_KEY.format(self.instance), json.dumps(beat), ex=HEARTBEAT_TTL)
        if counts:
            pipe.rpush(COUNTS_KEY, json.dumps({"instance": self.instance, **counts}))
            pipe.ltrim(COUNTS_KEY, -COUNTS_KEEP, -1)
        pipe.execute()

    def run(self, stop: threading.Event) -> None:
        from monitoring.alerts import watch_collector

        failing = False
        while not stop.wait(FLUSH_SECONDS):
            try:
                self.report()
                watch_collector()
                failing = False
            except Exception:  # noqa: BLE001 — keep reporting, whatever happens
                if not failing:  # once per outage, not every 15 seconds
                    logger.warning("monitoring: could not report", exc_info=True)
                failing = True


_started = False


def start() -> None:
    """Called once by asgi.py when a web instance boots."""
    global _started
    if _started or not settings.MONITOR_INSTANCE:
        return
    _started = True
    threading.Thread(
        target=Reporter(settings.MONITOR_INSTANCE).run, args=(threading.Event(),), name="monitoring", daemon=True,
    ).start()


def heartbeat(instance: str) -> dict | None:
    raw = redis_connection().get(HEARTBEAT_KEY.format(instance))
    return json.loads(raw) if raw else None
