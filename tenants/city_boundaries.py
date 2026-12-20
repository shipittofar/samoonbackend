"""City / region boundaries for branch service areas.

An owner who says "we serve all of Tehran" picks the city by name; its
boundary is stored on the branch as an ordinary named polygon
(``{"type": "polygon", "name": "تهران", "points": [...]}``), so every
"is the customer inside?" check keeps working unchanged.

Boundaries come from an OpenStreetMap Nominatim server (``NOMINATIM_URL``,
default the public one), are simplified to at most ``MAX_POINTS`` vertices
and cached for a month: the public server allows about one request a second
and city borders hardly ever move.
"""
from __future__ import annotations

import json
import logging
import math
import urllib.parse
import urllib.request
from typing import Any

from django.conf import settings
from django.core.cache import cache

from tenants.service_area import MAX_POLYGON_POINTS

logger = logging.getLogger(__name__)

DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org"
# Generic client name (Nominatim's policy asks automated clients to name themselves).
USER_AGENT = "SamoonServiceArea/1.0"
TIMEOUT = 8
CACHE_SECONDS = 30 * 24 * 3600
MAX_RESULTS = 5
MAX_POINTS = 400
MAX_QUERY_LENGTH = 100
# OSM kinds that are a settled place or an administrative area.
ACCEPTED_CLASSES = {"boundary", "place"}

# Stored areas must stay within the service-area contract.
MAX_POINTS = min(MAX_POINTS, MAX_POLYGON_POINTS)


class CityBoundaryError(Exception):
    """The boundary server could not be reached or answered nonsense."""


def _ring_area(ring: list[list[float]]) -> float:
    """Planar area (degrees²) — only used to pick the biggest ring."""
    total = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i - 1]
        x2, y2 = ring[i]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def _outer_ring(geojson: dict[str, Any]) -> list[list[float]] | None:
    kind = geojson.get("type")
    coords = geojson.get("coordinates")
    if not isinstance(coords, list):
        return None
    if kind == "Polygon":
        rings = [coords[0]] if coords else []
    elif kind == "MultiPolygon":
        # Islands/exclaves: keep the main body of the city.
        rings = [poly[0] for poly in coords if poly]
    else:
        return None
    rings = [r for r in rings if isinstance(r, list) and len(r) >= 4]
    if not rings:
        return None
    return max(rings, key=_ring_area)


def _perpendicular(p: list[float], a: list[float], b: list[float]) -> float:
    (x, y), (x1, y1), (x2, y2) = p, a, b
    dx, dy = x2 - x1, y2 - y1
    if dx == 0 and dy == 0:
        return math.hypot(x - x1, y - y1)
    return abs(dy * x - dx * y + x2 * y1 - y2 * x1) / math.hypot(dx, dy)


def _douglas_peucker(points: list[list[float]], tolerance: float) -> list[list[float]]:
    # Iterative, so a long border can't hit the recursion limit.
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        start, end = stack.pop()
        best, index = 0.0, -1
        for i in range(start + 1, end):
            d = _perpendicular(points[i], points[start], points[end])
            if d > best:
                best, index = d, i
        if index != -1 and best > tolerance:
            keep[index] = True
            stack.append((start, index))
            stack.append((index, end))
    return [p for p, k in zip(points, keep) if k]


def simplify_ring(ring: list[list[float]], max_points: int = MAX_POINTS) -> list[list[float]]:
    """Fewer vertices, same shape; drops the closing duplicate point."""
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) <= max_points:
        return ring
    tolerance = 0.0005
    out = ring
    while len(out) > max_points:
        out = _douglas_peucker(ring + [ring[0]], tolerance)[:-1]
        tolerance *= 1.6
    return out


def _to_result(item: dict[str, Any]) -> dict[str, Any] | None:
    if item.get("class") not in ACCEPTED_CLASSES:
        return None
    ring = _outer_ring(item.get("geojson") or {})
    if not ring:
        return None
    simplified = simplify_ring(ring)
    if len(simplified) < 3:
        return None
    address = item.get("address") or {}
    name = (
        item.get("name")
        or address.get("city")
        or address.get("town")
        or (item.get("display_name") or "").split(",")[0]
    ).strip()
    return {
        "id": f"{item.get('osm_type', '')}:{item.get('osm_id', '')}",
        "name": name[:120],
        "displayName": (item.get("display_name") or name)[:300],
        "points": [{"lat": round(lat, 6), "lng": round(lng, 6)} for lng, lat in simplified],
    }


def _fetch(query: str | None, language: str, **extra: Any) -> list[dict[str, Any]]:
    base = getattr(settings, "NOMINATIM_URL", "") or DEFAULT_NOMINATIM_URL
    params = {
        "format": "jsonv2",
        "polygon_geojson": 1,
        "polygon_threshold": 0.0005,
        "addressdetails": 1,
        "limit": 10,
        "accept-language": language,
        **extra,
    }
    if query:
        params["q"] = query
    params = urllib.parse.urlencode(params)
    req = urllib.request.Request(
        f"{base.rstrip('/')}/search?{params}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 — configured map server
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # network, HTTP, JSON
        logger.warning("City boundary lookup failed: %s", exc)
        raise CityBoundaryError("boundary server unavailable") from exc
    if not isinstance(payload, list):
        raise CityBoundaryError("unexpected boundary server answer")
    return payload


def search_city_boundaries(query: str, language: str = "fa", country_code: str = "") -> list[dict[str, Any]]:
    """Up to ``MAX_RESULTS`` places named like ``query`` (in ``country_code``), each with its border."""
    query = " ".join((query or "").split())[:MAX_QUERY_LENGTH]
    if len(query) < 2:
        return []
    language = (language or "fa").split(",")[0].split("-")[0][:8] or "fa"
    code = "".join(ch for ch in (country_code or "") if ch.isalpha())[:2].lower()
    key = f"city-boundaries:v2:{language}:{code}:{query.lower()}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _fetch(query, language, **({"countrycodes": code} if code else {})):
        r = _to_result(item)
        if r and r["id"] not in seen:
            seen.add(r["id"])
            results.append(r)
        if len(results) >= MAX_RESULTS:
            break
    cache.set(key, results, CACHE_SECONDS)
    return results


# A branch's stored city border: small enough to ship to every visitor.
BRANCH_BORDER_POINTS = 200


def lookup_city_border(name: str, country_code: str = "") -> list[dict[str, float]] | None:
    """The border of the city ``name`` in ``country_code``; ``None`` if unknown.

    Raises CityBoundaryError when the map server can't be reached.
    """
    name = " ".join((name or "").split())[:MAX_QUERY_LENGTH]
    if not name:
        return None
    extra = {"countrycodes": country_code.lower()} if country_code else {}
    # Structured first ("the city called X"), then free text for towns and
    # districts the structured search misses.
    for query, params in ((None, {"city": name, **extra}), (name, extra)):
        for item in _fetch(query, "en", **params):
            if item.get("class") not in ACCEPTED_CLASSES:
                continue
            ring = _outer_ring(item.get("geojson") or {})
            if not ring:
                continue
            simplified = simplify_ring(ring, BRANCH_BORDER_POINTS)
            if len(simplified) >= 3:
                return [{"lat": round(lat, 6), "lng": round(lng, 6)} for lng, lat in simplified]
    return None
