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

from geo.address_format import plain, street_line

logger = logging.getLogger(__name__)

CACHE_SECONDS = 7 * 24 * 3600
FAILURE_CACHE_SECONDS = 120  # don't hammer a service that is down


def _empty(lat: float, lng: float) -> dict:
    return {
        "formatted_address": "",
        "country": "",
        "province": "",
        "city": "",
        "city_id": None,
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
        city_candidates=[str(address[k]) for k in ("city", "town", "village", "municipality", "county") if address.get(k)],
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


def match_city(result: dict, language: str) -> dict:
    """Swap the map server's city text ("شهر بابل") for the platform's city: id, name, province."""
    from geo.models import City
    from geo.services import resolve_city

    out = {k: v for k, v in result.items() if k != "city_candidates"}
    country = (out.get("country") or "").upper()[:2]
    lat, lng = out.get("latitude"), out.get("longitude")
    city = None
    for name in result.get("city_candidates") or [out.get("city")]:
        city = resolve_city(name, country)
        if city is not None:
            break
    if city is None and country and lat is not None and lng is not None:
        # The nearest listed town within ~10 km.
        near = City.objects.filter(
            country_code=country, latitude__range=(lat - 0.1, lat + 0.1), longitude__range=(lng - 0.1, lng + 0.1),
        ).select_related("province")
        city = min(near, key=lambda c: (c.latitude - lat) ** 2 + (c.longitude - lng) ** 2, default=None)
    if city is None:
        return out
    out["city"] = city.name_for(language)
    out["city_id"] = city.id
    if city.province is not None:
        out["province"] = city.province.name_for(language)
    return out


def reverse_geocode(lat: float, lng: float, language: str = "fa") -> dict:
    language = (language or "fa").split(",")[0].split("-")[0].strip().lower()[:5] or "fa"
    result = match_city(_reverse_geocode(lat, lng, language), language)
    # The map server's own line lists every administrative level; show the
    # street line as the language writes it (the city has its own field).
    result["formatted_address"] = plain(street_line(result, language))
    return result


def _reverse_geocode(lat: float, lng: float, language: str) -> dict:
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
