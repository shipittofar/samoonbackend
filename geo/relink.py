"""Link rows saved before city ids existed to their city (data migrations, ``manage.py relink_cities``)."""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def relink(model, *, country_attr: str | None, default_country: str = "", province_field: str | None = "province") -> tuple[int, list[str]]:
    """Set geo_city and canonical city/province text on every row; returns (linked, names not found)."""
    from geo.services import normalize_location

    linked = 0
    missing: set[str] = set()
    fields = ["city", "geo_city"] + ([province_field] if province_field else [])
    for obj in model.objects.exclude(city="").iterator(chunk_size=500):
        before = tuple(getattr(obj, f if f != "geo_city" else "geo_city_id") for f in fields)
        country = (getattr(obj, country_attr, "") if country_attr else "") or default_country
        normalize_location(obj, country_code=country, province_field=province_field)
        if obj.geo_city_id:
            linked += 1
        else:
            missing.add(f"{country}:{obj.city}")
        if tuple(getattr(obj, f if f != "geo_city" else "geo_city_id") for f in fields) != before:
            model.objects.filter(pk=obj.pk).update(**{f if f != "geo_city" else "geo_city_id": getattr(obj, f if f != "geo_city" else "geo_city_id") for f in fields})
    if missing:
        logger.warning("Cities not recognised (%s): %s", len(missing), ", ".join(sorted(missing)[:200]))
    return linked, sorted(missing)
