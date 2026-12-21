"""Finding cities and provinces, and showing their names in the viewer's language."""
from __future__ import annotations

from geo.models import City, Province
from geo.text import keys_for, norm, strip_place_words


def request_language(request) -> str:
    if request is None:
        return "fa"
    return (
        request.query_params.get("lang") if hasattr(request, "query_params") else None
    ) or request.headers.get("Accept-Language", "") or "fa"


def search_cities(*, country_code: str = "", province_code: str = "", query: str = "", limit: int = 50):
    qs = City.objects.select_related("province")
    if country_code:
        qs = qs.filter(country_code=country_code.upper()[:2])
    if province_code:
        qs = qs.filter(province_id=province_code)
    q = norm(strip_place_words(query))
    if not q:
        return list(qs.order_by("-population", "name_en")[:limit])
    # Names that start with what was typed first, then names that contain it.
    first = list(qs.filter(search__contains=f"|{q}").order_by("-population", "name_en")[:limit])
    if len(first) >= limit:
        return first
    seen = {c.id for c in first}
    rest = qs.filter(search__contains=q).exclude(id__in=seen).order_by("-population", "name_en")[: limit - len(first)]
    return first + list(rest)


def resolve_city(text: str | None, country_code: str | None = "", province_code: str | None = "") -> City | None:
    """The city a typed or stored name means ("بابل", "Babol", "شهر بابل"), largest first; None if unsure."""
    keys = keys_for(text)
    if not keys:
        return None
    qs = City.objects.all()
    if country_code:
        qs = qs.filter(country_code=country_code.upper()[:2])
    if province_code:
        qs = qs.filter(province_id=province_code)
    exact = norm(text)
    stripped = norm(strip_place_words(text))
    for wanted in dict.fromkeys([exact, stripped]):
        if not wanted:
            continue
        # `search` is "|key|key|…|", so "|key|" matches whole names only.
        found = qs.filter(search__contains=f"|{wanted}|").order_by("-population").first()
        if found is not None:
            return found
    return None


def resolve_province(text: str | None, country_code: str | None = "") -> Province | None:
    keys = keys_for(text)
    if not keys:
        return None
    qs = Province.objects.all()
    if country_code:
        qs = qs.filter(country_code=country_code.upper()[:2])
    for p in qs:
        if keys & (keys_for(p.name_fa) | keys_for(p.name_en) | keys_for(p.name_ar) | {p.code.lower()}):
            return p
    return None


def city_name(city_id: int | None, fallback: str = "", language: str | None = "fa") -> str:
    """The city's name in ``language``; ``fallback`` (the stored text) when there is no id."""
    if not city_id:
        return fallback
    city = _city_cache().get(city_id)
    if city is None:
        city = City.objects.filter(pk=city_id).only("name_en", "name_fa", "name_ar", "province_id").first()
        if city is None:
            return fallback
        _city_cache()[city_id] = city
    return city.name_for(language)


def city_province_code(city_id: int | None) -> str:
    if not city_id:
        return ""
    city = _city_cache().get(city_id)
    if city is None:
        city = City.objects.filter(pk=city_id).only("name_en", "name_fa", "name_ar", "province_id").first()
        if city is None:
            return ""
        _city_cache()[city_id] = city
    return city.province_id or ""


def province_name(code: str | None, fallback: str = "", language: str | None = "fa") -> str:
    if not code:
        return fallback
    provinces = _province_cache()
    if not provinces:
        provinces.update({p.code: p for p in Province.objects.all()})
    p = provinces.get(code)
    return p.name_for(language) if p else fallback


# Process-wide caches: the data only changes when load_geo runs (which clears them).
_CITY_CACHE: dict[int, City] = {}
_PROVINCE_CACHE: dict[str, Province] = {}


def _city_cache() -> dict[int, City]:
    if len(_CITY_CACHE) > 20000:
        _CITY_CACHE.clear()
    return _CITY_CACHE


def _province_cache() -> dict[str, Province]:
    return _PROVINCE_CACHE


def clear_caches() -> None:
    _CITY_CACHE.clear()
    _PROVINCE_CACHE.clear()


def serialize_city(city: City, language: str | None) -> dict:
    province = city.province
    return {
        "id": city.id,
        "name": city.name_for(language),
        "names": {"fa": city.name_fa or city.name_en, "en": city.name_en},
        "canonical": city.canonical_name,
        "countryCode": city.country_code,
        "provinceCode": city.province_id or "",
        "provinceName": province.name_for(language) if province else "",
        "provinceCanonical": (province.name_fa or province.name_en) if province else "",
        "timeZone": city.time_zone,
        "latitude": city.latitude,
        "longitude": city.longitude,
    }


def serialize_province(p: Province, language: str | None) -> dict:
    return {
        "code": p.code,
        "name": p.name_for(language),
        "names": {"fa": p.name_fa or p.name_en, "en": p.name_en},
        "canonical": p.name_fa or p.name_en,
        "countryCode": p.country_code,
    }


def apply_city(obj, city: City | None, *, city_field: str = "city", province_field: str | None = "province",
               city_fk: str = "geo_city", country_code_field: str | None = None) -> None:
    """Set the object's city id and its text fields to the canonical names."""
    setattr(obj, f"{city_fk}_id", city.id if city else None)
    if city is None:
        return
    setattr(obj, city_field, city.canonical_name[:100])
    if province_field:
        p = city.province
        setattr(obj, province_field, ((p.name_fa or p.name_en) if p else "")[:100])
    if country_code_field:
        setattr(obj, country_code_field, city.country_code)


def normalize_location(obj, *, country_code: str, city_field: str = "city", province_field: str | None = "province",
                       city_fk: str = "geo_city") -> None:
    """Keep an object's city id and city/province text in step (call before saving).

    The id wins when its city still carries the stored name in some language;
    otherwise the text is looked up (older clients send names only).
    """
    text = getattr(obj, city_field, "") or ""
    city_id = getattr(obj, f"{city_fk}_id", None)
    city = City.objects.select_related("province").filter(pk=city_id).first() if city_id else None
    if city is not None and text and not (keys_for(text) & (keys_for(city.name_fa) | keys_for(city.name_en) | keys_for(city.name_ar))):
        city = None  # the name was changed without the id
    if city is None and text:
        province_code = ""
        if province_field and getattr(obj, province_field, ""):
            p = resolve_province(getattr(obj, province_field), country_code)
            province_code = p.code if p else ""
        city = resolve_city(text, country_code, province_code) or (resolve_city(text, country_code) if province_code else None)
    if city is None:
        setattr(obj, f"{city_fk}_id", None)
        if province_field and getattr(obj, province_field, ""):
            p = resolve_province(getattr(obj, province_field), country_code)
            if p:
                setattr(obj, province_field, (p.name_fa or p.name_en)[:100])
        return
    apply_city(obj, city, city_field=city_field, province_field=province_field, city_fk=city_fk)
