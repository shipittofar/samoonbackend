from django.db import models


class ServerSample(models.Model):
    """The server and its shared services, once a minute. A number that could
    not be read is empty, never zero."""

    at = models.DateTimeField(unique=True)
    cpu_percent = models.FloatField(null=True)
    cpu_count = models.PositiveSmallIntegerField(null=True)
    load1 = models.FloatField(null=True)
    memory_used = models.BigIntegerField(null=True)
    memory_total = models.BigIntegerField(null=True)
    disk_used = models.BigIntegerField(null=True)
    disk_total = models.BigIntegerField(null=True)
    db_connections = models.PositiveIntegerField(null=True)
    db_max_connections = models.PositiveIntegerField(null=True)
    db_size = models.BigIntegerField(null=True)
    redis_memory = models.BigIntegerField(null=True)
    # {"celery": 0, "heavy": 3}: jobs waiting per queue.
    queues = models.JSONField(default=dict)
    # Queues that had a live worker, or null when that could not be asked.
    workers = models.JSONField(null=True)

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return f"{self.at:%Y-%m-%d %H:%M}"


class InstanceMinute(models.Model):
    """Requests one web instance answered in one minute."""

    at = models.DateTimeField()
    instance = models.CharField(max_length=40)
    requests = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)  # 5xx answers
    slow = models.PositiveIntegerField(default=0)  # over reporter.SLOW_MS
    total_ms = models.BigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["at", "instance"], name="monitoring_instance_minute")]


class RouteHour(models.Model):
    """Requests per API route and hour, all instances together. The route is
    the URL pattern, so ids and slugs of people or businesses are not kept."""

    hour = models.DateTimeField()
    method = models.CharField(max_length=10)
    route = models.CharField(max_length=200)
    requests = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)
    total_ms = models.BigIntegerField(default=0)
    max_ms = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["hour", "method", "route"], name="monitoring_route_hour")]


class Alert(models.Model):
    """A problem from when it was noticed until it was gone."""

    kind = models.CharField(max_length=40)
    # What it is about when there can be several: the instance or the queue.
    subject = models.CharField(max_length=40, blank=True, default="")
    data = models.JSONField(default=dict)
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "subject"], condition=models.Q(closed_at__isnull=True), name="monitoring_one_open_alert",
            )
        ]

    def __str__(self):
        return f"{self.kind} {self.subject}".strip()
