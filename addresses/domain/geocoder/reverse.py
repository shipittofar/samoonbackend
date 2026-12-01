"""Coordinates -> city / area / street ("reverse geocoding").

Used for the "Near you: <area>, <city>" label and to prefill address forms
after a map tap. Asks an OpenStreetMap Nominatim server (the public one by
default; set GEOCODER_REVERSE_URL to a self-hosted or commercial compatible
one). Results are cached per ~11 m cell, so a page only costs one lookup per
place. It never raises: when the service is slow or unreachable the caller
gets empty fields (the label simply shows no city) instead of an error.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

CACHE_SECONDS = 7 * 24 * 3600
FAILURE_CACHE_SECONDS = 120  # don't hammer a service that is down


def _empty(lat: float, lng: float) -> dict:
    return {
        "formatted_address": "",
        "country": "",
        "province": "",
        "city": "",
        "district": "",
        "street": "",
        "building_number": "",
        "postal_code": "",
        "latitude": lat,
        "longitude": lng,
    }


def _first(address: dict, *keys: str) -> str:
    for key in keys:
        value = address.get(key)
        if value:
            return str(value)
    return ""


def parse_nominatim(data: dict, lat: float, lng: float) -> dict:
    result = _empty(lat, lng)
    address = data.get("address") or {}
    result.update(
        formatted_address=str(data.get("display_name") or ""),
        country=_first(address, "country_code").upper(),
        province=_first(address, "state", "province", "region"),
        city=_first(address, "city", "town", "village", "municipality", "county"),
        district=_first(address, "suburb", "neighbourhood", "city_district", "quarter", "district"),
        street=_first(address, "road", "pedestrian", "street"),
        building_number=_first(address, "house_number"),
        postal_code=_first(address, "postcode"),
    )
    return result


def _fetch(lat: float, lng: float, language: str) -> dict | None:
    base = getattr(settings, "GEOCODER_REVERSE_URL", "")
    if not base:
        return None
    query = urllib.parse.urlencode(
        {"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lng:.6f}", "zoom": 18, "addressdetails": 1}
    )
    request = urllib.request.Request(
        f"{base}?{query}",
        headers={
            # Nominatim's usage policy requires an identifying User-Agent.
            "User-Agent": getattr(settings, "GEOCODER_USER_AGENT", "Samoon/1.0"),
            "Accept-Language": language or "fa",
            "Accept": "application/json",
        },
    )
    timeout = float(getattr(settings, "GEOCODER_TIMEOUT_SECONDS", 4))
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 — fixed https URL from settings
        return json.loads(response.read().decode("utf-8"))


def reverse_geocode(lat: float, lng: float, language: str = "fa") -> dict:
    language = (language or "fa").split(",")[0].split("-")[0].strip().lower()[:5] or "fa"
    key = f"revgeo:v1:{language}:{lat:.4f}:{lng:.4f}"
    cached = cache.get(key)
    if cached is not None:
        return {**cached, "latitude": lat, "longitude": lng}
    try:
        data = _fetch(lat, lng, language)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        logger.warning("reverse geocoding failed for %.3f,%.3f", lat, lng, exc_info=True)
        cache.set(key, _empty(lat, lng), FAILURE_CACHE_SECONDS)
        return _empty(lat, lng)
    if not isinstance(data, dict) or data.get("error"):
        result = _empty(lat, lng)
    else:
        result = parse_nominatim(data, lat, lng)
    cache.set(key, result, CACHE_SECONDS)
    return result
