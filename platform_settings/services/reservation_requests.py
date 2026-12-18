"""Suggested special requests on the reservation page.

Stored as PlatformSetting(key="reservation.request_presets"). Superusers
keep the list in the console; guests see the enabled ones as chips above the
special-requests box and tap one to add its text. Later the list will be
ordered per guest (their tastes) and grow by itself; the shape leaves room
for that with ``tags``.

Value: {"presets": [{"id", "text": {"fa", "en", "ar"}, "enabled", "tags"}]}
in display order.
"""
from __future__ import annotations

import re

from django.db import transaction
from rest_framework.exceptions import ValidationError

from platform_settings.models import PlatformSetting, PlatformSettingChange

KEY = "reservation.request_presets"
LANGS = ("fa", "en", "ar")
MAX_PRESETS = 40
MAX_TEXT = 120
MAX_TAGS = 8

DEFAULT_PRESETS = [
    {"id": "birthday", "text": {"fa": "تولد داریم", "en": "It's a birthday", "ar": "لدينا عيد ميلاد"}, "tags": ["occasion"]},
    {"id": "anniversary", "text": {"fa": "سالگرد ازدواج", "en": "Wedding anniversary", "ar": "ذكرى الزواج"}, "tags": ["occasion"]},
    {"id": "window", "text": {"fa": "میز کنار پنجره", "en": "Table by the window", "ar": "طاولة بجانب النافذة"}, "tags": ["seating"]},
    {"id": "quiet", "text": {"fa": "جای آرام", "en": "A quiet spot", "ar": "مكان هادئ"}, "tags": ["seating"]},
    {"id": "high-chair", "text": {"fa": "صندلی کودک", "en": "High chair for a child", "ar": "كرسي أطفال"}, "tags": ["family"]},
    {"id": "wheelchair", "text": {"fa": "دسترسی با ویلچر", "en": "Wheelchair access", "ar": "وصول بكرسي متحرك"}, "tags": ["access"]},
    {"id": "allergy", "text": {"fa": "حساسیت غذایی دارم", "en": "I have a food allergy", "ar": "لدي حساسية غذائية"}, "tags": ["diet"]},
    {"id": "vegetarian", "text": {"fa": "گیاه‌خوار هستیم", "en": "We're vegetarian", "ar": "نحن نباتيون"}, "tags": ["diet"]},
]

_ID = re.compile(r"[^a-z0-9-]+")


def _clean_text(raw) -> dict:
    if isinstance(raw, str):
        raw = {"fa": raw}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for lang in LANGS:
        value = raw.get(lang)
        if isinstance(value, str) and value.strip():
            out[lang] = " ".join(value.split())[:MAX_TEXT]
    return out


def _normalize(data) -> list[dict]:
    raw = data.get("presets") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ValidationError({"presets": "Must be a list."})
    if len(raw) > MAX_PRESETS:
        raise ValidationError({"presets": f"At most {MAX_PRESETS} suggestions."})
    seen: set[str] = set()
    presets = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        text = _clean_text(item.get("text"))
        if not text:
            continue
        base = _ID.sub("-", str(item.get("id") or "").strip().lower()).strip("-")[:40] or f"preset-{index + 1}"
        preset_id, n = base, 2
        while preset_id in seen:
            preset_id, n = f"{base}-{n}", n + 1
        seen.add(preset_id)
        tags = item.get("tags") if isinstance(item.get("tags"), list) else []
        presets.append({
            "id": preset_id,
            "text": text,
            "enabled": item.get("enabled") is not False,
            "tags": [str(t).strip()[:30] for t in tags if str(t).strip()][:MAX_TAGS],
        })
    return presets


def get_presets() -> tuple[list[dict], bool]:
    """(presets, customized): the saved list, or the built-in one."""
    row = PlatformSetting.objects.filter(key=KEY).first()
    if row is None or not isinstance(row.value, dict):
        return [{**p, "enabled": True} for p in DEFAULT_PRESETS], False
    return list(row.value.get("presets") or []), True


def save_presets(*, user, data) -> list[dict]:
    presets = _normalize(data)
    actor = user if getattr(user, "is_authenticated", False) else None
    with transaction.atomic():
        row = PlatformSetting.objects.select_for_update().filter(key=KEY).first()
        previous = row.value if row else None
        row = row or PlatformSetting(key=KEY)
        row.value = {"presets": presets}
        row.updated_by = actor
        row.save()
        PlatformSettingChange.objects.create(key=KEY, previous_value=previous, new_value=row.value, changed_by=actor)
    return presets


def reset_presets() -> None:
    PlatformSetting.objects.filter(key=KEY).delete()
