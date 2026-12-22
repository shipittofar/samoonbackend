"""Once a minute (Celery beat): the instances' counts and the server's numbers
go into the database, then the alerts are checked."""
from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

from monitoring.models import Alert, InstanceMinute, RouteHour, ServerSample
from monitoring.reporter import COUNTS_KEY, redis_connection

logger = logging.getLogger(__name__)

COLLECTED_KEY = "monitoring:collected-at"
CPU_KEY = "monitoring:cpu-times"
KEEP = timedelta(days=8)  # the page shows up to 7 days
KEEP_ALERTS = timedelta(days=90)


def _quiet(read, default=None):
    """One number that cannot be read must not cost the others."""
    try:
        return read()
    except Exception:  # noqa: BLE001
        logger.warning("monitoring: %s failed", getattr(read, "__name__", "read"), exc_info=True)
        return default


# ── The server ───────────────────────────────────────────────────────────────
# /proc/stat, /proc/meminfo and the disk under "/" are the server's own inside
# a container too, so no access to Docker is needed.


def cpu_percent() -> float | None:
    """Average over the time since the last collection."""
    try:
        with open("/proc/stat") as fh:
            times = [int(x) for x in fh.readline().split()[1:9]]
    except (OSError, ValueError):
        return None
    total, idle = sum(times), times[3] + times[4]  # idle + waiting for the disk
    before = cache.get(CPU_KEY)
    cache.set(CPU_KEY, [total, idle], 600)
    if not before or total <= before[0]:
        return None
    return round(100 * (1 - (idle - before[1]) / (total - before[0])), 1)


def memory() -> tuple[int | None, int | None]:
    try:
        with open("/proc/meminfo") as fh:
            info = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in fh)}
        return info["MemTotal"] - info["MemAvailable"], info["MemTotal"]
    except (OSError, ValueError, KeyError, IndexError):
        return None, None


def load1() -> float | None:
    return round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None


def database() -> dict:
    if connection.vendor != "postgresql":
        return {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'),"
            " current_setting('max_connections')::int, pg_database_size(current_database())"
        )
        used, most, size = cursor.fetchone()
    return {"db_connections": used, "db_max_connections": most, "db_size": size}


def queue_lengths() -> dict:
    import redis

    client = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=5)
    try:
        return {q: client.llen(q) for q in (settings.CELERY_TASK_DEFAULT_QUEUE, settings.HEAVY_QUEUE)}
    finally:
        client.close()


def live_queues() -> list[str]:
    """Queues with a worker that answers."""
    from SmartRestaurant.celery import app

    answers = app.control.inspect(timeout=2).active_queues() or {}
    return sorted({q["name"] for queues in answers.values() for q in queues})


def take_sample(at: datetime) -> ServerSample:
    used, total = memory()
    disk = _quiet(lambda: shutil.disk_usage("/"))
    values = {
        "cpu_percent": cpu_percent(),
        "cpu_count": os.cpu_count(),
        "load1": _quiet(load1),
        "memory_used": used,
        "memory_total": total,
        "disk_used": disk.used if disk else None,
        # What programs can really fill: some blocks are reserved for root.
        "disk_total": disk.used + disk.free if disk else None,
        "redis_memory": _quiet(lambda: redis_connection().info("memory")["used_memory"]),
        "queues": _quiet(queue_lengths, {}),
        "workers": _quiet(live_queues),
        **_quiet(database, {}),
    }
    return ServerSample.objects.update_or_create(at=at, defaults=values)[0]


# ── The instances' counts ────────────────────────────────────────────────────


def _time(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, tz=dt_timezone.utc)


def _add(model, key: dict, sums: dict, biggest: dict | None = None) -> None:
    biggest = biggest or {}
    row, created = model.objects.get_or_create(**key, defaults={**sums, **biggest})
    if not created:
        model.objects.filter(pk=row.pk).update(
            **{k: F(k) + v for k, v in sums.items()}, **{k: Greatest(F(k), v) for k, v in biggest.items()},
        )


def store_counts() -> int:
    """Move the waiting reports from Redis to the database. They leave Redis
    only after the database has them."""
    client = redis_connection()
    raw = client.lrange(COUNTS_KEY, 0, 999)
    if not raw:
        return 0
    minutes: dict[tuple, list[int]] = {}
    routes: dict[tuple, list[int]] = {}
    for item in raw:
        report = json.loads(item)
        for at, *values in report["minutes"]:
            kept = minutes.setdefault((at, report["instance"]), [0, 0, 0, 0])
            for i, v in enumerate(values):
                kept[i] += v
        for hour, method, route, n, errors, total_ms, max_ms in report["routes"]:
            kept = routes.setdefault((hour, method, route), [0, 0, 0, 0])
            kept[0] += n
            kept[1] += errors
            kept[2] += total_ms
            kept[3] = max(kept[3], max_ms)
    with transaction.atomic():
        for (at, instance), (n, errors, slow, total_ms) in minutes.items():
            _add(InstanceMinute, {"at": _time(at), "instance": instance},
                 {"requests": n, "errors": errors, "slow": slow, "total_ms": total_ms})
        for (hour, method, route), (n, errors, total_ms, max_ms) in routes.items():
            _add(RouteHour, {"hour": _time(hour), "method": method, "route": route},
                 {"requests": n, "errors": errors, "total_ms": total_ms}, {"max_ms": max_ms})
    client.ltrim(COUNTS_KEY, len(raw), -1)
    return len(raw)


def collect(now: datetime | None = None) -> dict:
    from monitoring.alerts import check_alerts

    now = now or timezone.now()
    reports = _quiet(store_counts, 0)
    take_sample(now.replace(second=0, microsecond=0))
    cache.set(COLLECTED_KEY, now.timestamp(), None)
    return {"reports": reports, "alerts": check_alerts(now)}


def cleanup(now: datetime | None = None) -> dict:
    now = now or timezone.now()
    return {
        "samples": ServerSample.objects.filter(at__lt=now - KEEP).delete()[0],
        "minutes": InstanceMinute.objects.filter(at__lt=now - KEEP).delete()[0],
        "routes": RouteHour.objects.filter(hour__lt=now - KEEP).delete()[0],
        "alerts": Alert.objects.filter(closed_at__lt=now - KEEP_ALERTS).delete()[0],
    }
