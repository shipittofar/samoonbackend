"""Platform presets: ready-made settings superusers prepare for owners.

Kinds (``data`` shape, validated by ``clean_data``):

* ``working_hours`` — a weekly schedule, the branch form's format:
  ``{"days": [{"day": "Monday", "open": "09:00", "close": "23:00", "isClosed": false}, … 7 days]}``
* ``reservation_rules`` — ``{field: number}`` for the fields of
  reservations.services.rules (each within its limits).
* ``website_layout`` — design choices only (theme, section order/visibility,
  section styles, hero layout, navigation order). Never the owner's texts,
  photos or videos.

An owner applies a preset by filling their own form with it and saving as
usual, so applying needs no new permission: nothing here writes to a branch.
"""
from __future__ import annotations

import re
import uuid

from django.conf import settings
from django.db import models
from rest_framework.exceptions import ValidationError

KINDS = ("working_hours", "reservation_rules", "website_layout")
TRANSLATION_LANGUAGES = ("en", "ar")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class PlatformPreset(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=30, choices=[(k, k) for k in KINDS], db_index=True)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    translations = models.JSONField(default=dict, blank=True)
    business_types = models.JSONField(default=list, blank=True, help_text="Empty = offered to every business.")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    data = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "platform_preset"
        ordering = ["kind", "sort_order", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.kind})"

    def localized(self, language: str | None) -> tuple[str, str]:
        entry = (self.translations or {}).get(language or "") or {}
        return (entry.get("name") or self.name, entry.get("description") or self.description)

    def offered_to(self, business_types) -> bool:
        mine = set(self.business_types or [])
        return not mine or not business_types or bool(mine & set(business_types))


# ── data validation ──────────────────────────────────────────────────────────

def _fail(message: str):
    raise ValidationError({"data": message})


def _working_hours(data) -> dict:
    days = data.get("days") if isinstance(data, dict) else None
    if not isinstance(days, list):
        _fail("working_hours needs {\"days\": [...]}.")
    by_day = {}
    for row in days:
        if not isinstance(row, dict) or row.get("day") not in DAYS:
            _fail(f"Each day needs a \"day\" of {', '.join(DAYS)}.")
        if row["day"] in by_day:
            _fail(f"{row['day']} appears twice.")
        closed = bool(row.get("isClosed"))
        open_, close = str(row.get("open") or ""), str(row.get("close") or "")
        if not closed:
            if not TIME.match(open_) or not TIME.match(close):
                _fail(f"{row['day']}: times must look like 09:00.")
            if open_ >= close:
                _fail(f"{row['day']}: closing must be after opening.")
        by_day[row["day"]] = {
            "day": row["day"],
            "open": open_ if TIME.match(open_) else "09:00",
            "close": close if TIME.match(close) else "17:00",
            "isClosed": closed,
        }
    if set(by_day) != set(DAYS):
        _fail("All seven days are needed.")
    return {"days": [by_day[d] for d in DAYS]}


def _reservation_rules(data) -> dict:
    from reservations.services.rules import LIMITS

    if not isinstance(data, dict):
        _fail("reservation_rules must be an object.")
    clean = {}
    for field, value in data.items():
        if field not in LIMITS:
            _fail(f"Unknown rule '{field}'.")
        if value in (None, ""):
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            _fail(f"{field} must be a whole number.")
        low, high = LIMITS[field]
        if not low <= number <= high:
            _fail(f"{field} must be between {low} and {high}.")
        clean[field] = number
    if not clean:
        _fail("Set at least one rule.")
    return clean


_SHORT = 80


def _text(value) -> str | None:
    return value[:_SHORT] if isinstance(value, str) and value else None


def _ordered_list(items, *, limit: int = 40) -> list:
    if not isinstance(items, list):
        return []
    rows = []
    for item in items[:limit]:
        if isinstance(item, dict) and _text(item.get("key")):
            rows.append({
                "key": _text(item["key"]),
                "enabled": bool(item.get("enabled", True)),
                "order": int(item.get("order") or 0) if str(item.get("order") or 0).lstrip("-").isdigit() else 0,
            })
    return rows


def _flat(obj, keys) -> dict:
    if not isinstance(obj, dict):
        return {}
    return {k: _text(obj[k]) for k in keys if _text(obj.get(k))}


THEME_KEYS = ("borderRadius", "cardStyle", "darkModePreference", "primaryColor", "accentColor", "backgroundColor", "fontFamily")
HERO_KEYS = ("layout", "backgroundType", "backgroundGradient", "backgroundSolid", "alignment", "primaryCta", "secondaryCta")
SECTION_TEMPLATE_KEYS = ("gallery", "reviews", "contact", "about")


def website_design(data) -> dict:
    """Only the design parts of a website layout (no texts, photos or videos)."""
    if not isinstance(data, dict):
        _fail("website_layout must be an object.")
    clean = {
        "brandTheme": _text(data.get("brandTheme")),
        "theme": _flat(data.get("theme"), THEME_KEYS),
        "heroConfig": _flat(data.get("heroConfig"), HERO_KEYS),
        "sectionTemplates": _flat(data.get("sectionTemplates"), SECTION_TEMPLATE_KEYS),
        "sections": _ordered_list(data.get("sections")),
        "navItems": _ordered_list(data.get("navItems")),
    }
    clean = {k: v for k, v in clean.items() if v}
    if not clean:
        _fail("The design is empty.")
    return clean


def clean_data(kind: str, data) -> dict:
    if kind == "working_hours":
        return _working_hours(data)
    if kind == "reservation_rules":
        return _reservation_rules(data)
    if kind == "website_layout":
        return website_design(data)
    raise ValidationError({"kind": f"Unknown kind. Use one of: {', '.join(KINDS)}."})
