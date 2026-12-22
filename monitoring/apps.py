from django.apps import AppConfig


class MonitoringConfig(AppConfig):
    """Server status for platform superusers: what each web instance, the
    server, PostgreSQL, Redis and Celery are doing, with history and alerts.

    Read-only by design: nothing here can restart or change the server, and
    no container gets access to Docker.

    Flow: every web instance counts its own requests in memory and hands them
    to Redis every few seconds with a heartbeat (reporter.py); a Celery job
    collects them with the server's numbers into the database once a minute
    (collector.py) and opens or closes alerts (alerts.py).
    """

    name = "monitoring"
    default_auto_field = "django.db.models.BigAutoField"
