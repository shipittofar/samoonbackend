from django.apps import AppConfig


class AnalyticsConfig(AppConfig):
    """Console analytics: revenue, orders, reservations and menu performance,
    worked out from orders and reservations (no tables of its own)."""

    name = "analytics"
    default_auto_field = "django.db.models.BigAutoField"
