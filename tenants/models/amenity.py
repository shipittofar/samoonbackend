"""Branch amenities (Wi-Fi, parking, …): a list platform superusers keep.

Each amenity belongs to one or more business types, so a gym owner never
sees "outdoor seating". Names are kept per language in ``names``
(``{"fa": "وای‌فای", "en": "Wi-Fi", "ar": "واي فاي"}``). Branches store the
amenity ``key`` in ``Branch.amenities``; responses add the name in the
viewer's language (see ``tenants.amenities``).
"""
from __future__ import annotations

from django.db import models


class Amenity(models.Model):
    key = models.SlugField(max_length=64, unique=True, help_text="Stable id stored on branches, e.g. wifi.")
    icon = models.CharField(max_length=64, blank=True, default="", help_text="Optional icon name or emoji.")
    business_types = models.JSONField(default=list, blank=True, help_text="Business types that offer it.")
    names = models.JSONField(default=dict, blank=True, help_text='{"fa": "...", "en": "...", "ar": "..."}')
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenants_amenity"
        ordering = ["sort_order", "key"]

    def __str__(self) -> str:
        return self.key

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from tenants.amenities import clear_cache

        clear_cache()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        from tenants.amenities import clear_cache

        clear_cache()
        return result
