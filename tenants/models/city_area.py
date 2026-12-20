"""The border of a city, shared by every branch in it.

A branch's service area is its whole city unless the owner edits it
(tenants.service_area). The border is looked up once per city in the
background (tenants.services.city_areas) and reused by all its branches.
"""
from django.db import models


class CityAreaStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    READY = "ready", "Ready"
    # The map server knows no border for this name.
    MISSING = "missing", "Missing"
    # The map server could not be reached; retried later.
    FAILED = "failed", "Failed"


class CityArea(models.Model):
    country_code = models.CharField(max_length=2, blank=True)
    # Normalised city name (tenants.services.city_areas.city_key).
    key = models.CharField(max_length=120)
    name = models.CharField(max_length=120)
    # [{"lat": .., "lng": ..}, ...] — the outer ring, simplified.
    points = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=CityAreaStatus.choices, default=CityAreaStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    fetched_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["country_code", "key"], name="uniq_city_area_country_key"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.country_code or '—'}) [{self.status}]"
