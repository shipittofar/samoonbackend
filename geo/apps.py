from django.apps import AppConfig


class GeoConfig(AppConfig):
    """Provinces and cities of every country (GeoNames), picked by id everywhere."""

    name = "geo"
    default_auto_field = "django.db.models.BigAutoField"
