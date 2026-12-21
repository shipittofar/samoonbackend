"""Provinces (first-level divisions) and cities of every country.

Loaded from GeoNames (geo/data, ``manage.py load_geo``): cities with more than
1000 people worldwide, plus every county and district seat of Iran. Forms
pick a city from this list and store its id; names are shown in the
viewer's language (``name_for``), so the same city never appears once in
Persian and once in English.
"""
from __future__ import annotations

from django.db import models


def _pick(fa: str, en: str, ar: str, language: str | None) -> str:
    lang = (language or "fa").split(",")[0].split("-")[0].strip().lower()
    if lang == "fa":
        return fa or en
    if lang == "ar":
        return ar or en
    return en or fa


class Province(models.Model):
    # GeoNames first-level division key, e.g. "IR.26" (Tehran).
    code = models.CharField(max_length=24, primary_key=True)
    country_code = models.CharField(max_length=2, db_index=True)
    name_en = models.CharField(max_length=200)
    name_fa = models.CharField(max_length=200, blank=True, default="")
    name_ar = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "geo_province"
        ordering = ("country_code", "name_en")

    def name_for(self, language: str | None) -> str:
        return _pick(self.name_fa, self.name_en, self.name_ar, language)

    def __str__(self) -> str:
        return f"{self.name_en} ({self.code})"


class City(models.Model):
    # The GeoNames id: stable across data updates.
    id = models.PositiveIntegerField(primary_key=True)
    country_code = models.CharField(max_length=2)
    province = models.ForeignKey(Province, null=True, blank=True, on_delete=models.SET_NULL, related_name="cities")
    name_en = models.CharField(max_length=200)
    name_fa = models.CharField(max_length=200, blank=True, default="")
    name_ar = models.CharField(max_length=200, blank=True, default="")
    # Normalized names in every language as "|key|key|…|" (geo.text.keys_for), for search.
    search = models.TextField(blank=True, default="")
    time_zone = models.CharField(max_length=64, blank=True, default="")
    population = models.PositiveBigIntegerField(default=0)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    class Meta:
        db_table = "geo_city"
        indexes = [
            models.Index(fields=["country_code", "-population"], name="geo_city_country_pop_idx"),
            models.Index(fields=["province", "-population"], name="geo_city_province_pop_idx"),
        ]

    def name_for(self, language: str | None) -> str:
        return _pick(self.name_fa, self.name_en, self.name_ar, language)

    @property
    def canonical_name(self) -> str:
        """What text fields store: Persian (the platform's language), else English."""
        return self.name_fa or self.name_en

    def __str__(self) -> str:
        return f"{self.name_en} ({self.country_code})"
