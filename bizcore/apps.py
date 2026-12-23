from django.apps import AppConfig


class BizcoreConfig(AppConfig):
    """What the business modules (inventory now, accounting later) share."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "bizcore"
