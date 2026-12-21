from django.apps import AppConfig


class SearchHistoryConfig(AppConfig):
    """What signed-in customers searched for (places and words), most used first."""

    name = "search_history"
    default_auto_field = "django.db.models.BigAutoField"
