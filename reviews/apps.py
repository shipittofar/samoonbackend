from django.apps import AppConfig


class ReviewsConfig(AppConfig):
    """Customer reviews of businesses, branches and menu items, plus the
    owner's links to their reviews on other sites (Google Maps, TripAdvisor…)."""

    name = "reviews"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from reviews import signals  # noqa: F401 — drops cached ratings on review changes
