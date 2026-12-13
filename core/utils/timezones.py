"""Where a branch is in time, and dates written the way each reader expects.

One rule for a branch's zone, used everywhere a branch's day or clock is
read (opening hours, bookings, daily stats, allowances): the branch's own
zone; "UTC" — the untouched model default, not a place — or a missing or
unknown zone means the platform's BUSINESS_TIME_ZONE (Tehran by default).

Notification texts are rendered in the reader's language: Persian readers
get the Persian (Solar Hijri) calendar and Persian digits, everyone else
the Gregorian calendar — the same as the website.
"""
from __future__ import annotations

import re
from datetime import date
from zoneinfo import ZoneInfo

from django.conf import settings


def business_zone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.BUSINESS_TIME_ZONE)
    except (KeyError, ValueError, OSError):
        return ZoneInfo("Asia/Tehran")


def zone_or_none(name: str | None) -> ZoneInfo | None:
    name = (name or "").strip()
    if not name or name == "UTC":
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


def branch_zone(branch) -> ZoneInfo:
    """The branch's time zone, or the platform's when it has none."""
    return zone_or_none(getattr(branch, "time_zone", "")) or business_zone()


def branch_zone_name(branch) -> str:
    return branch_zone(branch).key


def branch_zone_field():
    """A read-only serializer field with the object's branch time zone, so a
    page shows the branch's clock wherever the reader is."""
    from rest_framework import serializers

    class BranchZoneField(serializers.Field):
        def __init__(self, **kwargs):
            kwargs.setdefault("source", "branch")
            kwargs["read_only"] = True
            super().__init__(**kwargs)

        def to_representation(self, branch):
            return branch_zone_name(branch)

    return BranchZoneField()


# ── Calendars ────────────────────────────────────────────────────────────────

def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Gregorian → Persian (Solar Hijri) date, the arithmetic every Iranian
    calendar uses (valid for the whole Gregorian range in use)."""
    g_d_m = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + g_d_m[gm - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        return jy, 1 + days // 31, 1 + days % 31
    return jy, 7 + (days - 186) // 30, 1 + (days - 186) % 30


PERSIAN_MONTHS = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)
ARABIC_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)
ENGLISH_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def localize_digits(text: str, language: str) -> str:
    return text.translate(_PERSIAN_DIGITS) if language == "fa" else text


def format_day(day: date, language: str) -> str:
    """20 آذر 1405 (in Persian digits) · Dec 11, 2026 · 11 ديسمبر 2026."""
    if language == "fa":
        jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
        return localize_digits(f"{jd} {PERSIAN_MONTHS[jm - 1]} {jy}", "fa")
    if language == "ar":
        return f"{day.day} {ARABIC_MONTHS[day.month - 1]} {day.year}"
    return f"{ENGLISH_MONTHS[day.month - 1]} {day.day}, {day.year}"


_WHEN = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2}))?$")
_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})$")


def localize_when(value: str, language: str) -> str:
    """A wall-clock value stored in notification data ("2026-12-11 19:30",
    "2026-12-11" or "19:30") written for the reader; anything else as is."""
    text = str(value).strip()
    m = _WHEN.match(text)
    if m:
        y, mo, d, hh, mm = m.groups()
        try:
            day_text = format_day(date(int(y), int(mo), int(d)), language)
        except ValueError:
            return text
        if hh is None:
            return day_text
        sep = "، " if language in ("fa", "ar") else ", "
        return f"{day_text}{sep}{localize_digits(f'{int(hh):02d}:{mm}', language)}"
    if _CLOCK.match(text):
        hh, mm = text.split(":")
        return localize_digits(f"{int(hh):02d}:{mm}", language)
    return text
