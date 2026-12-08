"""The site footer, edited by platform superusers in the console.

Stored as PlatformSetting(key="site.footer"). Until a superuser saves one the
site shows its built-in default footer (src/lib/site-footer.ts in the
frontend), so this module only checks and keeps what is saved.

Parts (all optional; texts are {"fa", "en", "ar"}):

* ``receipt`` — the links, laid out like an order receipt: sections of lines
  (label, link, a short note such as "free"), a total line and a barcode link;
* ``timeOfDay`` — a greeting that changes with the hour (morning, noon…), each
  with a button, in one time zone;
* ``occasions`` — date ranges (Yalda, Nowruz, Ramadan…) that dress the footer
  in a theme with their own message;
* ``details`` — small touches: steaming cup, tray "back to top", live numbers
  (shown only above a minimum), a signature line;
* ``contact``, ``socials`` (only those with a link are shown) and ``trust``
  (badge such as Enamad: link + picture).

The public read also carries live numbers (orders today, active businesses),
cached for a few minutes.
"""
from __future__ import annotations

import re
from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from platform_settings.models import PlatformSetting

FOOTER_KEY = "site.footer"
LANGS = ("fa", "en", "ar")
THEMES = {"yalda", "nowruz", "ramadan", "custom"}
DISPLAY_MODES = ("open", "compact", "collapsed")
SLOT_ICONS = {"sunrise", "sun", "coffee", "sunset", "moon"}
SOCIALS = {"instagram", "telegram", "bale", "eitaa", "rubika", "whatsapp", "x", "linkedin", "youtube", "aparat"}
STATS_CACHE_KEY = "site-footer-stats"
STATS_TTL = 300

MAX_SECTIONS, MAX_LINES, MAX_SLOTS, MAX_OCCASIONS, MAX_SOCIALS, MAX_TRUST = 4, 8, 6, 24, 10, 4
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _err(field: str, message: str):
    raise ValidationError({field: message})


def _text(raw, field: str, limit: int = 160) -> dict:
    """{"fa": …, "en": …, "ar": …}; a plain string fills every language."""
    if raw is None:
        return {lang: "" for lang in LANGS}
    if isinstance(raw, str):
        raw = {lang: raw for lang in LANGS}
    if not isinstance(raw, dict):
        _err(field, "Must be a text in each language.")
    out = {}
    for lang in LANGS:
        value = raw.get(lang, "")
        if not isinstance(value, str):
            _err(field, "Must be text.")
        value = value.strip()
        if len(value) > limit:
            _err(field, f"At most {limit} characters.")
        out[lang] = value
    return out


def _link(raw, field: str, *, required=False) -> str:
    value = (raw or "").strip() if isinstance(raw, str) else ""
    if not value:
        if required:
            _err(field, "Enter a link.")
        return ""
    lowered = value.lower()
    if len(value) > 500:
        _err(field, "The link is too long.")
    if lowered.startswith(("javascript:", "data:", "vbscript:", "//")):
        _err(field, "Not an allowed link.")
    if not (value.startswith("/") or lowered.startswith(("https://", "http://", "mailto:", "tel:"))):
        _err(field, "A link starts with /, https://, mailto: or tel:.")
    return value


def _web(raw, field: str) -> str:
    value = _link(raw, field)
    if value and not value.lower().startswith("https://"):
        _err(field, "Use an https:// address.")
    return value


def _id(raw, fallback: str) -> str:
    value = raw.strip()[:60] if isinstance(raw, str) and raw.strip() else fallback
    return re.sub(r"[^A-Za-z0-9_-]", "-", value)


def _list(raw, field: str, limit: int) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        _err(field, "Must be a list.")
    if len(raw) > limit:
        _err(field, f"At most {limit}.")
    return raw


def _bool(raw, default: bool) -> bool:
    return raw if isinstance(raw, bool) else default


def _receipt(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    sections = []
    for i, sec in enumerate(_list(raw.get("sections"), "receipt.sections", MAX_SECTIONS)):
        if not isinstance(sec, dict):
            _err("receipt.sections", "Each section must be an object.")
        lines = []
        for j, line in enumerate(_list(sec.get("lines"), "receipt.lines", MAX_LINES)):
            if not isinstance(line, dict):
                _err("receipt.lines", "Each line must be an object.")
            label = _text(line.get("label"), "receipt.lines.label", 60)
            if not any(label.values()):
                _err("receipt.lines.label", "Each line needs a label.")
            lines.append({
                "id": _id(line.get("id"), f"line-{i}-{j}"),
                "label": label,
                "href": _link(line.get("href"), "receipt.lines.href", required=True),
                "note": _text(line.get("note"), "receipt.lines.note", 24),
                "enabled": _bool(line.get("enabled"), True),
            })
        sections.append({
            "id": _id(sec.get("id"), f"section-{i}"),
            "title": _text(sec.get("title"), "receipt.sections.title", 40),
            "lines": lines,
        })
    return {
        "title": _text(raw.get("title"), "receipt.title", 40),
        "subtitle": _text(raw.get("subtitle"), "receipt.subtitle", 80),
        "sections": sections,
        "totalLabel": _text(raw.get("totalLabel"), "receipt.totalLabel", 30),
        "totalValue": _text(raw.get("totalValue"), "receipt.totalValue", 60),
        "thanks": _text(raw.get("thanks"), "receipt.thanks", 100),
        "barcodeHref": _link(raw.get("barcodeHref"), "receipt.barcodeHref") or "/",
    }


def _time_of_day(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    zone = raw.get("timeZone") if isinstance(raw.get("timeZone"), str) and raw.get("timeZone") else "Asia/Tehran"
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        _err("timeOfDay.timeZone", "Unknown time zone.")
    slots = []
    for i, slot in enumerate(_list(raw.get("slots"), "timeOfDay.slots", MAX_SLOTS)):
        if not isinstance(slot, dict):
            _err("timeOfDay.slots", "Each time must be an object.")
        start, end = slot.get("from"), slot.get("to")
        if not (isinstance(start, str) and _TIME.match(start) and isinstance(end, str) and _TIME.match(end)):
            _err("timeOfDay.slots", "From and to are times like 06:30.")
        slots.append({
            "id": _id(slot.get("id"), f"slot-{i}"),
            "from": start,
            "to": end,
            "icon": slot.get("icon") if slot.get("icon") in SLOT_ICONS else "sun",
            "title": _text(slot.get("title"), "timeOfDay.title", 60),
            "subtitle": _text(slot.get("subtitle"), "timeOfDay.subtitle", 140),
            "ctaLabel": _text(slot.get("ctaLabel"), "timeOfDay.ctaLabel", 40),
            "ctaHref": _link(slot.get("ctaHref"), "timeOfDay.ctaHref"),
        })
    return {"enabled": _bool(raw.get("enabled"), True), "timeZone": zone, "slots": slots}


def _occasions(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    items = []
    for i, occ in enumerate(_list(raw.get("items"), "occasions.items", MAX_OCCASIONS)):
        if not isinstance(occ, dict):
            _err("occasions.items", "Each occasion must be an object.")
        start, end = occ.get("from"), occ.get("to")
        if not (isinstance(start, str) and _DATE.match(start) and isinstance(end, str) and _DATE.match(end)):
            _err("occasions.items", "From and to are dates like 2026-12-21.")
        if start > end:
            _err("occasions.items", "The start date is after the end date.")
        color = occ.get("accent")
        items.append({
            "id": _id(occ.get("id"), f"occasion-{i}"),
            "theme": occ.get("theme") if occ.get("theme") in THEMES else "custom",
            "from": start,
            "to": end,
            "name": _text(occ.get("name"), "occasions.name", 40),
            "message": _text(occ.get("message"), "occasions.message", 140),
            "emoji": (occ.get("emoji") or "")[:8] if isinstance(occ.get("emoji"), str) else "",
            "accent": color if isinstance(color, str) and _COLOR.match(color) else "",
            "enabled": _bool(occ.get("enabled"), True),
        })
    return {"enabled": _bool(raw.get("enabled"), True), "items": items}


def _details(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    try:
        minimum = max(0, min(1_000_000, int(raw.get("liveStatsMinimum", 10))))
    except (TypeError, ValueError):
        minimum = 10
    return {
        "steamingCup": _bool(raw.get("steamingCup"), True),
        "trayBackToTop": _bool(raw.get("trayBackToTop"), True),
        "liveStats": _bool(raw.get("liveStats"), True),
        "liveStatsMinimum": minimum,
        "signature": _text(raw.get("signature"), "details.signature", 80),
    }


def _display(raw) -> dict:
    """How the footer shows: the homepage and every other page each pick open, compact or collapsed."""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for field, default in (("home", "open"), ("otherPages", "compact")):
        value = raw.get(field, default)
        if value not in DISPLAY_MODES:
            _err(f"display.{field}", "Choose open, compact or collapsed.")
        out[field] = value
    return out


def _contact(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    email = (raw.get("email") or "").strip() if isinstance(raw.get("email"), str) else ""
    if email and not _EMAIL.match(email):
        _err("contact.email", "Enter a valid email.")
    phone = (raw.get("phone") or "").strip() if isinstance(raw.get("phone"), str) else ""
    if phone and not re.match(r"^[0-9+\-\s()]{5,24}$", phone):
        _err("contact.phone", "Enter a valid phone number.")
    return {"email": email, "phone": phone, "address": _text(raw.get("address"), "contact.address", 160)}


def _socials(raw) -> list:
    out = []
    for item in _list(raw, "socials", MAX_SOCIALS):
        if not isinstance(item, dict) or item.get("network") not in SOCIALS:
            _err("socials", "Unknown social network.")
        url = _web(item.get("url"), "socials.url")
        if url:
            out.append({"network": item["network"], "url": url})
    return out


def _trust(raw) -> list:
    out = []
    for i, item in enumerate(_list(raw, "trust", MAX_TRUST)):
        if not isinstance(item, dict):
            _err("trust", "Each badge must be an object.")
        image = _web(item.get("image"), "trust.image")
        if not image:
            continue
        out.append({
            "id": _id(item.get("id"), f"badge-{i}"),
            "name": _text(item.get("name"), "trust.name", 60),
            "image": image,
            "href": _web(item.get("href"), "trust.href"),
        })
    return out


def normalize(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError("The footer must be a JSON object.")
    return {
        "version": 1,
        "receipt": _receipt(raw.get("receipt")),
        "timeOfDay": _time_of_day(raw.get("timeOfDay")),
        "occasions": _occasions(raw.get("occasions")),
        "details": _details(raw.get("details")),
        "display": _display(raw.get("display")),
        "contact": _contact(raw.get("contact")),
        "socials": _socials(raw.get("socials")),
        "trust": _trust(raw.get("trust")),
    }


def get_footer() -> dict | None:
    row = PlatformSetting.objects.filter(key=FOOTER_KEY).first()
    return dict(row.value) if row and row.value else None


def save_footer(*, user, data) -> dict:
    footer = normalize(data)
    with transaction.atomic():
        row, _ = PlatformSetting.objects.select_for_update().get_or_create(key=FOOTER_KEY, defaults={"value": {}})
        row.value = footer
        row.updated_by = user if getattr(user, "is_authenticated", False) else None
        row.save()
    return footer


def reset_footer() -> None:
    """Back to the site's built-in footer."""
    PlatformSetting.objects.filter(key=FOOTER_KEY).delete()


def live_stats() -> dict:
    """Orders placed today (Tehran day, not cancelled) and active businesses."""
    cached = cache.get(STATS_CACHE_KEY)
    if cached is not None:
        return cached
    from orders.models import Order, OrderStatus
    from tenants.models import Tenant

    zone = ZoneInfo("Asia/Tehran")
    midnight = datetime.combine(timezone.now().astimezone(zone).date(), time.min, tzinfo=zone)
    stats = {
        "ordersToday": Order.objects.filter(created_at__gte=midnight).exclude(status=OrderStatus.CANCELLED).count(),
        "activeBusinesses": Tenant.objects.filter(is_active=True).count(),
    }
    cache.set(STATS_CACHE_KEY, stats, STATS_TTL)
    return stats
