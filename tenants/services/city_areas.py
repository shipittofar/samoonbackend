"""A branch's service area is its whole city unless the owner edits it.

* ``sync_branch_city_area`` — on branch save, links the branch to the shared
  ``CityArea`` of its city/country and queues the border lookup.
* ``fetch_city_area`` — looks the border up on the map server
  (tenants.city_boundaries) and stores it.
* ``area_contains`` — whether a point is inside a branch's effective area:
  the owner's edit (whole city ± parts, or an older circle/polygon), else the
  whole city. ``None`` when that can't be told yet (border not fetched).
"""
from __future__ import annotations

import logging
import math
import time
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from tenants.city_boundaries import CityBoundaryError, lookup_city_border
from tenants.models.city_area import CityArea, CityAreaStatus

logger = logging.getLogger(__name__)

RETRY_AFTER = timedelta(hours=6)
MAX_ATTEMPTS = 10
EARTH_RADIUS_KM = 6371.0088
_LOCATION_FIELDS = {"city", "country", "country_code"}


def city_key(name: str | None) -> str:
    """Same city, same key: case, spacing, ZWNJ and Arabic/Persian letter forms ignored."""
    text = (name or "").replace("‌", " ").replace("ي", "ی").replace("ك", "ک").replace("ة", "ه")
    return " ".join(text.lower().split())[:120]


def _city_area_for(country_code: str, city: str) -> CityArea | None:
    key = city_key(city)
    if not key:
        return None
    code = (country_code or "").upper()[:2]
    area = CityArea.objects.filter(country_code=code, key=key).first()
    if area is None:
        try:
            with transaction.atomic():
                area = CityArea.objects.create(country_code=code, key=key, name=" ".join(city.split())[:120])
        except IntegrityError:  # created by a parallel save
            area = CityArea.objects.get(country_code=code, key=key)
    return area


def _needs_fetch(area: CityArea) -> bool:
    if area.status == CityAreaStatus.PENDING:
        return True
    if area.status == CityAreaStatus.FAILED and area.attempts < MAX_ATTEMPTS:
        return area.fetched_at is None or timezone.now() - area.fetched_at >= RETRY_AFTER
    return False


def queue_fetch(area: CityArea) -> None:
    if not getattr(settings, "CITY_AREA_LOOKUPS", True):
        return

    def _send() -> None:
        from tenants.tasks import fetch_city_area_task

        try:
            fetch_city_area_task.delay(area.id)
        except Exception as exc:  # broker down: the next save or the daily sweep retries
            logger.warning("Could not queue city border lookup for %s: %s", area.id, exc)

    transaction.on_commit(_send)


def sync_branch_city_area(branch, save_kwargs: dict[str, Any]) -> None:
    """Point ``branch.city_area`` at its city's border; call before saving."""
    update_fields = save_kwargs.get("update_fields")
    if update_fields is not None and not _LOCATION_FIELDS.intersection(update_fields):
        return
    key = city_key(branch.city)
    code = (branch.country_code or "").upper()[:2]
    current = branch.city_area if branch.city_area_id else None
    if current is not None and current.key == key and current.country_code == code:
        area = current
    else:
        area = _city_area_for(code, branch.city) if key else None
        branch.city_area = area
        if update_fields is not None:
            save_kwargs["update_fields"] = list(dict.fromkeys([*update_fields, "city_area"]))
    if area is not None and _needs_fetch(area):
        queue_fetch(area)


def fetch_city_area(area: CityArea) -> CityArea:
    """Look the border up and store the outcome (ready / missing / failed)."""
    area.attempts += 1
    area.fetched_at = timezone.now()
    try:
        points = lookup_city_border(area.name, area.country_code)
    except CityBoundaryError:
        area.status = CityAreaStatus.FAILED
    else:
        if points:
            area.points = points
            area.status = CityAreaStatus.READY
        else:
            area.points = []
            area.status = CityAreaStatus.MISSING
    area.save(update_fields=["attempts", "fetched_at", "points", "status", "updated_at"])
    return area


# The public map server asks for at most one request a second.
LOOKUP_PAUSE_SECONDS = 1.1


def retry_due_city_areas(limit: int = 200) -> int:
    """Daily: fetch borders still pending or due a retry."""
    import time

    due = CityArea.objects.filter(status__in=[CityAreaStatus.PENDING, CityAreaStatus.FAILED], attempts__lt=MAX_ATTEMPTS)
    count = 0
    for area in due.order_by("updated_at")[:limit]:
        if _needs_fetch(area):
            if count:
                time.sleep(LOOKUP_PAUSE_SECONDS)
            fetch_city_area(area)
            count += 1
    return count


# ── geometry ─────────────────────────────────────────────────────────────────

def point_in_polygon(lat: float, lng: float, polygon: list[dict[str, float]]) -> bool:
    """Ray casting; fine at city scale."""
    if len(polygon) < 3:
        return False
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        a, b = polygon[i], polygon[j]
        if (a["lat"] > lat) != (b["lat"] > lat):
            cross = (b["lng"] - a["lng"]) * (lat - a["lat"]) / (b["lat"] - a["lat"]) + a["lng"]
            if lng < cross:
                inside = not inside
        j = i
    return inside


def _distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def city_border(branch) -> list[dict[str, float]] | None:
    area = branch.city_area if branch.city_area_id else None
    if area is not None and area.status == CityAreaStatus.READY and len(area.points or []) >= 3:
        return area.points
    return None


def area_contains(branch, lat: float, lng: float) -> bool | None:
    """Inside the branch's effective area? ``None`` = can't tell (no border yet)."""
    custom = branch.service_area or None
    shape = (custom or {}).get("shape") or {}
    kind = shape.get("type")
    if kind == "circle":
        if branch.latitude is None or branch.longitude is None:
            return None
        return _distance_km(float(branch.latitude), float(branch.longitude), lat, lng) <= float(shape["radiusKm"])
    if kind == "polygon":
        return point_in_polygon(lat, lng, shape.get("points") or [])
    # The whole city, with the owner's parts added and taken away. Without
    # the border nothing is decided yet (the frontend does the same).
    border = city_border(branch)
    if border is None:
        return None
    if any(point_in_polygon(lat, lng, p) for p in shape.get("remove") or []):
        return False
    if any(point_in_polygon(lat, lng, p) for p in shape.get("add") or []):
        return True
    return point_in_polygon(lat, lng, border)
