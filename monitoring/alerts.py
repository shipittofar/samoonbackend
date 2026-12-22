"""When something is wrong with the server, tell the superusers: once when it
starts and once when it is over, not every minute in between."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, close_old_connections, transaction
from django.db.models import Sum
from django.utils import timezone

from monitoring.models import Alert, InstanceMinute, ServerSample

logger = logging.getLogger(__name__)

# Longer than replacing an instance takes, so an update is not an alarm.
INSTANCE_SILENT = 180
COLLECTOR_SILENT = 300
LIMITS = {
    "disk": 85,  # percent
    "memory": 90,
    "cpu": 90,
    "db_connections": 80,
    "errors": 5,  # percent of the last 5 minutes' requests ...
    "errors_min": 10,  # ... and at least this many
    "queue": 100,  # waiting jobs
}
# A problem that comes back this soon is the same problem: no second message.
SAME_PROBLEM = timedelta(minutes=30)


def _percent(used, total) -> float | None:
    return round(100 * used / total, 1) if used is not None and total else None


def _lasting(samples: list[ServerSample], minutes: int, value, limit) -> float | None:
    """The newest value when the last ``minutes`` samples were all at the limit."""
    values = [value(s) for s in samples[:minutes]]
    if len(values) < minutes or any(v is None or v < limit for v in values):
        return None
    return values[0]


def find_problems(now: datetime) -> dict[tuple[str, str], dict]:
    from monitoring.reporter import heartbeat

    problems: dict[tuple[str, str], dict] = {}
    for instance in settings.WEB_INSTANCES:
        beat = heartbeat(instance)
        # Never seen: not deployed here (or this is the very first minute).
        if beat and now.timestamp() - beat["at"] > INSTANCE_SILENT:
            problems["instance_down", instance] = {}

    samples = list(ServerSample.objects.filter(at__gt=now - timedelta(minutes=15))[:10])
    if samples:
        disk = _percent(samples[0].disk_used, samples[0].disk_total)
        if disk is not None and disk >= LIMITS["disk"]:
            problems["disk_full", ""] = {"percent": disk}
        for kind, minutes, value, limit in (
            ("memory_high", 5, lambda s: _percent(s.memory_used, s.memory_total), LIMITS["memory"]),
            ("cpu_high", 10, lambda s: s.cpu_percent, LIMITS["cpu"]),
            ("db_connections_high", 3, lambda s: _percent(s.db_connections, s.db_max_connections), LIMITS["db_connections"]),
        ):
            found = _lasting(samples, minutes, value, limit)
            if found is not None:
                problems[kind, ""] = {"percent": found}
        for queue in (settings.CELERY_TASK_DEFAULT_QUEUE, settings.HEAVY_QUEUE):
            waiting = _lasting(samples, 5, lambda s: s.queues.get(queue), LIMITS["queue"])
            if waiting is not None:
                problems["queue_long", queue] = {"count": waiting}
            if len(samples) >= 3 and all(s.workers is not None and queue not in s.workers for s in samples[:3]):
                problems["worker_down", queue] = {}

    recent = InstanceMinute.objects.filter(at__gte=now - timedelta(minutes=5)).aggregate(n=Sum("requests"), e=Sum("errors"))
    if recent["n"] and recent["e"] >= LIMITS["errors_min"]:
        share = _percent(recent["e"], recent["n"])
        if share >= LIMITS["errors"]:
            problems["errors_high", ""] = {"percent": share, "count": recent["e"]}
    return problems


def open_alert(kind: str, subject: str, data: dict, now: datetime) -> bool:
    """True when this is news."""
    current = Alert.objects.filter(kind=kind, subject=subject, closed_at__isnull=True).first()
    if current:
        return False
    again = Alert.objects.filter(kind=kind, subject=subject, closed_at__gt=now - SAME_PROBLEM).first()
    try:
        with transaction.atomic():
            if again:
                again.closed_at = None
                again.data = data
                again.save(update_fields=["closed_at", "data"])
                return False
            Alert.objects.create(kind=kind, subject=subject, data=data, opened_at=now)
    except IntegrityError:  # the other instance was faster
        return False
    logger.error("monitoring alert: %s %s %s", kind, subject, data)
    _tell(f"server_{kind}", subject, data)
    return True


def close_alert(alert: Alert, now: datetime) -> None:
    if Alert.objects.filter(pk=alert.pk, closed_at__isnull=True).update(closed_at=now):
        _tell(f"server_{alert.kind}_over", alert.subject, alert.data)


def _tell(type_: str, subject: str, data: dict) -> None:
    from notifications import events

    events.server_alert(type_, {**data, "subject": subject})


def check_alerts(now: datetime | None = None) -> int:
    """Called by the collector every minute; returns how many are open."""
    now = now or timezone.now()
    problems = find_problems(now)
    for (kind, subject), data in problems.items():
        open_alert(kind, subject, data, now)
    for alert in Alert.objects.filter(closed_at__isnull=True):
        # The collector itself just ran, so "collector_down" is over too.
        if (alert.kind, alert.subject) not in problems:
            close_alert(alert, now)
    return len(problems)


def watch_collector() -> None:
    """From the web instances: the collector runs in Celery, so it cannot
    report that Celery (or beat) has stopped."""
    from monitoring.collector import COLLECTED_KEY

    last = cache.get(COLLECTED_KEY)
    if last is None or time.time() - last < COLLECTOR_SILENT:
        return
    if not cache.add("monitoring:collector-watch", 1, 60):  # one instance, once a minute
        return
    try:
        open_alert("collector_down", "", {}, timezone.now())
    finally:
        close_old_connections()
