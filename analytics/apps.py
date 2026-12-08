from django.apps import AppConfig


class AnalyticsConfig(AppConfig):
    """Console analytics: revenue, orders, reservations and menu performance,
    worked out from orders and reservations, with daily order totals per
    branch counted ahead of time by Celery (analytics.models)."""

    name = "analytics"
    default_auto_field = "django.db.models.BigAutoField"
