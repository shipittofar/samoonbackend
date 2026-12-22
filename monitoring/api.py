"""Server status for platform superusers (/api/superadmin/monitoring/). Read-only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.core.cache import cache
from django.db.models import Max, Sum
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from monitoring.alerts import INSTANCE_SILENT, LIMITS
from monitoring.collector import COLLECTED_KEY
from monitoring.models import Alert, InstanceMinute, RouteHour, ServerSample
from monitoring.reporter import heartbeat
from superadmin.api.permissions import IsPlatformSuperuser

SUPERUSER = (IsAuthenticated, IsPlatformSuperuser)
# range -> (how far back, seconds per point on the charts)
RANGES = {"24h": (timedelta(hours=24), 600), "7d": (timedelta(days=7), 3600)}
ROUTE_ORDERS = {
    "slow": lambda r: r["avgMs"],
    "errors": lambda r: r["errors"],
    "busy": lambda r: r["requests"],
}


def _iso(epoch: float | None) -> str | None:
    return datetime.fromtimestamp(epoch, tz=dt_timezone.utc).isoformat() if epoch else None


def _range(request) -> tuple[timedelta, int]:
    return RANGES.get(request.query_params.get("range", ""), RANGES["24h"])


def _instances(now: datetime) -> list[dict]:
    recent = {
        r["instance"]: r
        for r in InstanceMinute.objects.filter(at__gte=now - timedelta(minutes=10))
        .values("instance").annotate(n=Sum("requests"), e=Sum("errors"), ms=Sum("total_ms"))
    }
    out = []
    for name in settings.WEB_INSTANCES:
        try:
            beat = heartbeat(name) or {}
        except Exception:  # noqa: BLE001 — Redis is away: "unknown", not an error page
            beat = {}
        r = recent.get(name, {"n": 0, "e": 0, "ms": 0})
        seen = beat.get("at")
        out.append({
            "name": name,
            "status": "unknown" if not seen else "up" if now.timestamp() - seen <= INSTANCE_SILENT else "down",
            "lastSeenAt": _iso(seen),
            "startedAt": _iso(beat.get("startedAt")),
            "version": beat.get("version") or "",
            "cpuPercent": beat.get("cpuPercent"),
            "memory": beat.get("memory"),
            "websockets": beat.get("websockets"),
            "requests10m": r["n"],
            "errors10m": r["e"],
            "avgMs10m": round(r["ms"] / r["n"]) if r["n"] else None,
        })
    return out


def _alert(a: Alert) -> dict:
    return {
        "id": a.id, "kind": a.kind, "subject": a.subject, "data": a.data,
        "openedAt": a.opened_at.isoformat(), "closedAt": a.closed_at.isoformat() if a.closed_at else None,
    }


class ServerStatusView(APIView):
    """GET — right now: instances, server, services and alerts."""

    permission_classes = SUPERUSER

    def get(self, request):
        now = timezone.now()
        s = ServerSample.objects.first()
        return Response({
            "now": now.isoformat(),
            "collectedAt": _iso(cache.get(COLLECTED_KEY)) or (s.at.isoformat() if s else None),
            "instances": _instances(now),
            "server": s and {
                "cpuPercent": s.cpu_percent, "cpuCount": s.cpu_count, "load1": s.load1,
                "memoryUsed": s.memory_used, "memoryTotal": s.memory_total,
                "diskUsed": s.disk_used, "diskTotal": s.disk_total,
                "dbConnections": s.db_connections, "dbMaxConnections": s.db_max_connections, "dbSize": s.db_size,
                "redisMemory": s.redis_memory,
            },
            "queues": [
                {
                    "name": q,
                    "waiting": s.queues.get(q) if s else None,
                    "workerUp": None if not s or s.workers is None else q in s.workers,
                }
                for q in (settings.CELERY_TASK_DEFAULT_QUEUE, settings.HEAVY_QUEUE)
            ],
            "limits": {"disk": LIMITS["disk"], "memory": LIMITS["memory"], "cpu": LIMITS["cpu"],
                       "dbConnections": LIMITS["db_connections"], "queue": LIMITS["queue"]},
            "openAlerts": [_alert(a) for a in Alert.objects.filter(closed_at__isnull=True)],
            "pastAlerts": [_alert(a) for a in Alert.objects.filter(closed_at__isnull=False)[:20]],
        })


class ServerHistoryView(APIView):
    """GET ?range=24h|7d — evenly spaced points; null where nothing was measured."""

    permission_classes = SUPERUSER

    def get(self, request):
        back, step = _range(request)
        end = int(timezone.now().timestamp()) // step * step
        first = end - int(back.total_seconds()) + step
        since = datetime.fromtimestamp(first, tz=dt_timezone.utc)
        points = {
            t: {"cpu": [], "memory": [], "queue": [], "db": [], "requests": {}, "errors": 0, "ms": 0}
            for t in range(first, end + 1, step)
        }

        def bucket(at):
            return points.get(int(at.timestamp()) // step * step)

        for at, cpu, used, total, queues, db in ServerSample.objects.filter(at__gte=since).values_list(
            "at", "cpu_percent", "memory_used", "memory_total", "queues", "db_connections",
        ).iterator():
            p = bucket(at)
            if p is None:
                continue
            if cpu is not None:
                p["cpu"].append(cpu)
            if used is not None and total:
                p["memory"].append(100 * used / total)
            if queues:
                p["queue"].append(sum(queues.values()))
            if db is not None:
                p["db"].append(db)
        for at, instance, n, errors, ms in InstanceMinute.objects.filter(at__gte=since).values_list(
            "at", "instance", "requests", "errors", "total_ms",
        ).iterator():
            p = bucket(at)
            if p is None:
                continue
            p["requests"][instance] = p["requests"].get(instance, 0) + n
            p["errors"] += errors
            p["ms"] += ms

        def average(values):
            return round(sum(values) / len(values), 1) if values else None

        rows = []
        for t, p in points.items():
            total = sum(p["requests"].values())
            measured = bool(p["cpu"] or p["memory"] or p["queue"] or total)
            rows.append({
                "at": _iso(t),
                "cpu": average(p["cpu"]),
                "memory": average(p["memory"]),
                "queue": max(p["queue"]) if p["queue"] else None,
                "dbConnections": max(p["db"]) if p["db"] else None,
                # Per minute, so both ranges read the same.
                "requests": {i: round(p["requests"].get(i, 0) * 60 / step, 2) for i in settings.WEB_INSTANCES}
                if measured else None,
                "errors": p["errors"] if measured else None,
                "avgMs": round(p["ms"] / total) if total else None,
            })
        return Response({"stepSeconds": step, "instances": settings.WEB_INSTANCES, "points": rows})


class ServerRoutesView(APIView):
    """GET ?range=24h|7d&order=slow|errors|busy — the 20 routes that matter most."""

    permission_classes = SUPERUSER

    def get(self, request):
        back, _ = _range(request)
        order = ROUTE_ORDERS.get(request.query_params.get("order", ""), ROUTE_ORDERS["slow"])
        rows = [
            {
                "method": r["method"], "route": r["route"], "requests": r["n"], "errors": r["e"],
                "avgMs": round(r["ms"] / r["n"]), "maxMs": r["top"],
            }
            for r in RouteHour.objects.filter(hour__gte=timezone.now() - back)
            .values("method", "route").annotate(n=Sum("requests"), e=Sum("errors"), ms=Sum("total_ms"), top=Max("max_ms"))
            if r["n"]
        ]
        if order is ROUTE_ORDERS["errors"]:
            rows = [r for r in rows if r["errors"]]
        rows.sort(key=order, reverse=True)
        return Response({"results": rows[:20]})
